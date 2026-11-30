"""Replay a fixed public QASPER dev slice against the installed ResearchWiki code."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import string
from tempfile import TemporaryDirectory

from researchwiki.app import ingest
from researchwiki.config import load_config
from researchwiki.index.database import Database
from researchwiki.llm.client import LLMClient
from researchwiki.qa.engine import answer_with_metadata
from researchwiki.qa.query import plan_question
from researchwiki.qa.retrieval import retrieve_plan
from researchwiki.qa.verification import answer_body, CITATION


DEV_SHA256 = "2ae7ee62a65b1c4225791c70de80c2aad4e8998cf1fd4f09a53103db4f21af93"
PAPERS = ("1503.00841", "1601.02403", "1603.01514", "1603.01987", "1603.08594", "1603.09631")


def ordered_paper_ids(dataset):
    """Keep the original six-paper slice, then continue through sorted dev ids."""
    ordered = [paper_id for paper_id in PAPERS if paper_id in dataset]
    known = set(ordered)
    ordered.extend(paper_id for paper_id in sorted(dataset) if paper_id not in known)
    return ordered


def iter_questions(dataset, limit, per_paper=2):
    """Select questions in paper order, at most `per_paper` from each paper."""
    if limit < 1:
        raise ValueError("limit must be a positive integer")
    rows = []
    for paper_id in ordered_paper_ids(dataset):
        if len(rows) >= limit:
            break
        for question in dataset[paper_id]["qas"][:per_paper]:
            if len(rows) >= limit:
                break
            rows.append((paper_id, question))
    return rows


def paper_text(paper):
    # One logical page for the released text; offsets are not PDF page numbers.
    text = paper["title"] + "\n\n"
    paragraphs = []
    for section in [{"section_name": "Abstract", "paragraphs": [paper["abstract"]]}, *paper["full_text"]]:
        text += "## " + (section["section_name"] or "") + "\n\n"
        for raw in section["paragraphs"]:
            value = raw.strip()
            if value:
                start = len(text)
                text += value + "\n\n"
                paragraphs.append((start, start + len(value), value))
    return text, paragraphs


def token_f1(prediction, reference):
    def tokens(text):
        text = text.lower().translate(str.maketrans("", "", string.punctuation))
        return re.sub(r"\b(a|an|the)\b", " ", text).split()
    pred, gold = tokens(prediction), tokens(reference)
    shared = sum((Counter(pred) & Counter(gold)).values())
    return 2 * shared / (len(pred) + len(gold)) if shared else 0.0


def answer_text(annotation):
    if annotation["unanswerable"]:
        return "Unanswerable"
    if annotation["yes_no"] is not None:
        return "Yes" if annotation["yes_no"] else "No"
    return annotation["free_form_answer"] or ", ".join(annotation["extractive_spans"])


def covered_paragraphs(spans, paragraphs):
    # A retrieved span must reach substantial paragraph content, not a boundary character.
    found = set()
    for span in spans:
        for start, end, text in paragraphs:
            overlap = min(span["char_end"], end) - max(span["char_start"], start)
            if overlap >= min(40, end - start):
                found.add(text)
    return found


def run(args):
    raw = args.dataset.read_bytes()
    if hashlib.sha256(raw).hexdigest() != DEV_SHA256:
        raise ValueError("Expected the unmodified QASPER v0.3 dev JSON (see benchmarks/README.md)")
    dataset = json.loads(raw)
    options = {"provider": "offline"}
    if args.provider_config:
        options = dict(load_config(args.provider_config).llm, max_retries=0, max_output_tokens=2048)
    client = LLMClient(options)
    if args.provider_config and not client.enabled:
        raise ValueError("No configured model for the requested generation run")
    rows = []
    with TemporaryDirectory(prefix="rw-public-qasper-") as temp:
        root = Path(temp)
        config = load_config(root)
        config.llm.update(provider="offline", api_key="")
        config.retrieval.update(query_rewrite=False, evidence_selection=args.strategy == "focused")
        config.retrieval["vector"]["enabled"] = config.retrieval["rerank"]["enabled"] = False
        grouped = []
        for paper_id, question in iter_questions(dataset, args.limit):
            if not grouped or grouped[-1][0] != paper_id:
                grouped.append((paper_id, []))
            grouped[-1][1].append(question)
        for paper_id, questions in grouped:
            paper = dataset[paper_id]
            text, paragraphs = paper_text(paper)
            source = root / (paper_id + ".md")
            source.write_text(text, encoding="utf-8")
            sid = hashlib.sha256(source.read_bytes()).hexdigest()
            ingest(config, source, quality_mode="basic")
            database = Database(config.db_path)
            try:
                for question in questions:
                    q = question["question"]
                    plan = plan_question(q)
                    ranked = retrieve_plan(config, database, plan, 5, "hybrid", [sid])
                    result = answer_with_metadata(q, ranked, client, {**config.retrieval, "top_k": 5, "wiki_language": "en"})
                    # Compare final five objects including any verified parent expansion.
                    predicted = covered_paragraphs([s for r in ranked for s in r["sources"]], paragraphs)
                    refs = [a["answer"] for a in question["answers"]]
                    corpus = {p[2] for p in paragraphs}
                    reference_sets = [{s.strip() for s in ref["evidence"] if s.strip()} for ref in refs]
                    gold = [g for g in reference_sets if g and g <= corpus]
                    recall = max((len(predicted & g) / len(g) for g in gold), default=None)
                    evidence_f1 = max((2 * len(predicted & g) / (len(predicted) + len(g)) for g in gold), default=None)
                    if result["mode"] == "llm":
                        answer = CITATION.sub("", answer_body(result["answer"])).strip()
                    else:
                        answer = " ".join(c["text"] for c in result.get("claims", []))
                    score = max((token_f1(answer, answer_text(ref)) for ref in refs), default=0.0)
                    by_number = {r["citation_index"]: r for r in result["sources"]}
                    gold_union = set().union(*gold)
                    used = {i for row in result.get("checks", []) for i in row["citation_indices"]}
                    cited = [by_number[i] for i in sorted(used) if i in by_number]
                    hits = sum(bool(covered_paragraphs(obj["provenance"], paragraphs) & gold_union) for obj in cited)
                    rows.append({"paper": paper_id, "question": question["question_id"], "mode": result["mode"],
                                 "evidence_recall_at_5": recall, "paragraph_f1_at_5": evidence_f1, "answer_token_f1": score,
                                 "gold_paragraph_citation_fraction": hits / len(cited) if gold and cited else None,
                                 "fallback_reason": result.get("fallback_reason")})
            finally:
                database.close()
    metrics = {}
    for key in ("evidence_recall_at_5", "paragraph_f1_at_5", "answer_token_f1", "gold_paragraph_citation_fraction"):
        values = [r[key] for r in rows if r[key] is not None]
        metrics[key] = {"n": len(values), "mean": round(sum(values) / len(values), 4) if values else None}
    return {"strategy": args.strategy, "dev_sha256": DEV_SHA256, "top_k": 5,
            "answer_mode": client.model if client.enabled else "offline_excerpts", "metrics": metrics, "cases": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--strategy", choices=("baseline", "focused"), default="baseline")
    parser.add_argument("--limit", type=int, default=11, help="questions to score; the historical regression slice is 11")
    parser.add_argument("--provider-config", type=Path, help="Explicitly enable a paid answer request per public question using this workspace's model")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = run(args)
    if args.output:
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"strategy": report["strategy"], "answer_mode": report["answer_mode"], "metrics": report["metrics"]}, indent=2))
