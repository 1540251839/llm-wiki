"""Answer a few fixed questions with two pipelines and keep the text for reading by hand.

`current`   the previous default: A2 (Wiki claims and original text), no vectors, no rerank.
`original`  A0 original text with BGE-M3 hybrid recall, BGE-Reranker-v2-M3, the relevance
            gate and the paper-evidence prompt.

Both run through the application's own answer entry. Cited passages are checked
against each question's reference evidence. Run it on a copy of the library.
"""
import argparse
import hashlib
import json
import sys
import time
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "benchmarks"))

from qasper import covered_paragraphs, iter_questions, paper_text
from qasper_compare import load_dataset
from qasper_variants import bge_settings, gold_sets
from research_evidence import score
from researchwiki.app import do_answer_events
from researchwiki.config import load_config


def configure(workspace, system, llm, url, threshold, language):
    config = load_config(workspace)
    config = replace(config, llm=dict(llm), retrieval=deepcopy(config.retrieval), qa=dict(config.qa),
                     wiki={**config.wiki, "language": language})
    if system == "original":
        vector, rerank = bge_settings(url)
        config.retrieval.update(evidence_strategy="A0", vector=vector, rerank=rerank)
        config.qa["evidence_min_relevance"] = threshold
    else:
        config.retrieval.update(evidence_strategy="A2", vector={"enabled": False}, rerank={"enabled": False})
    return config


def run(config, question, source_ids):
    started, result = time.monotonic(), None
    for item in do_answer_events(config, question, source_ids=source_ids):
        if item["event"] == "result":
            result = item["data"]
    cited = {n for check in result.get("checks", []) for n in check.get("citation_indices", [])}
    trace = result.get("retrieval_trace", [])
    return result, cited, {
        "seconds": round(time.monotonic() - started, 1),
        "strategy": next((s.get("strategy") for s in trace if s.get("stage") == "retrieval_strategy"), None),
        "rerank": sorted({s.get("rerank_status") for s in trace if s.get("stage") == "rerank" and s.get("rerank_status")}),
        "relevance_gate": next(({k: s.get(k) for k in ("status", "kept", "dropped", "dropped_scores")}
                                for s in trace if s.get("stage") == "evidence_relevance"), None)}


def describe(result, cited, covers):
    sources = result.get("sources", [])
    return {
        "mode": result.get("mode"), "answer": result.get("answer"),
        "context": [{"n": s["citation_index"], "title": s["title"][:80],
                     "locator": (s.get("provenance") or [{}])[0].get("locator"),
                     "section": (s.get("provenance") or [{}])[0].get("section"),
                     "cited": s["citation_index"] in cited, "reference": covers([s])} for s in sources],
        "cited_reference": any(covers([s]) for s in sources if s["citation_index"] in cited),
        "context_reference": any(covers([s]) for s in sources)}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--cases", nargs="*", default=[], help="ids from the cross-paper fixture")
    parser.add_argument("--qasper", type=Path, help="QASPER dev file; the workspace then holds the imported papers")
    parser.add_argument("--start", type=int, default=21)
    parser.add_argument("--count", type=int, default=4)
    parser.add_argument("--systems", nargs="+", default=["current", "original"])
    parser.add_argument("--min-relevance", type=float, default=0.0)
    parser.add_argument("--bge-url", default="http://127.0.0.1:8766/v1")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    workspace = args.workspace.resolve()
    if workspace == ROOT or ROOT in workspace.parents:
        raise SystemExit("Use a copy of the library.")
    llm = load_config(ROOT).llm
    items = []
    if args.qasper:
        dataset = load_dataset(args.qasper)
        for paper_id, question in iter_questions(dataset, args.start + args.count - 1)[args.start - 1:]:
            _, paragraphs = paper_text(dataset[paper_id])
            gold = gold_sets(paragraphs, question)
            sid = hashlib.sha256((workspace / "sources" / (paper_id + ".md")).read_bytes()).hexdigest()

            def covers(sources, paragraphs=paragraphs, gold=gold):
                spans = [span for s in sources for span in s.get("provenance") or []]
                found = covered_paragraphs(spans, paragraphs)
                return any(found & group for group in gold)
            items.append({"id": question["question_id"], "question": question["question"], "scope": [sid],
                          "covers": covers, "language": "en",
                          "reference": [a["answer"].get("free_form_answer") or a["answer"].get("extractive_spans")
                                        or ("yes" if a["answer"].get("yes_no") else "no" if a["answer"].get("yes_no") is False
                                            else "unanswerable") for a in question["answers"]]})
    cases = {case["id"]: case for case in json.loads(
        (ROOT / "benchmarks/fixtures/research-evidence-v1.json").read_text(encoding="utf-8"))["cases"]}
    for case_id in args.cases:
        case = cases[case_id]

        def covers(sources, anchors=case["anchors"]):
            return score(anchors, [{"sources": s.get("provenance") or []} for s in sources], "sources")["recall"] > 0
        items.append({"id": case_id, "question": case["question"], "scope": case.get("scope"), "covers": covers,
                      "language": "zh-CN", "type": case["type"],
                      "papers": len({anchor["source_id"] for anchor in case["anchors"]})})
    report = []
    for item in items:
        for system in args.systems:
            config = configure(workspace, system, llm, args.bge_url, args.min_relevance, item["language"])
            result, cited, meta = run(config, item["question"], item["scope"])
            row = {key: value for key, value in item.items() if key != "covers"}
            report.append({**row, "system": system, **meta, **describe(result, cited, item["covers"])})
            args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(item["id"], system, json.dumps({k: report[-1][k] for k in (
                "mode", "seconds", "strategy", "rerank", "cited_reference", "context_reference")}), flush=True)


if __name__ == "__main__":
    main()
