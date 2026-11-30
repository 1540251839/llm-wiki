"""Compare retrieval variants on a fixed QASPER slice.

Questions follow benchmarks/qasper.py: at most two per dev paper, the original
six papers first, then sorted ids. `--start 21 --count 60` is a slice that the
first 20 development questions never touched.

Model replies (passage grading) are cached on disk by prompt, so variants that
grade the same passages pay once and a rerun reproduces the same ranking.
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
from researchwiki.app import ingest
from researchwiki.config import load_config
from researchwiki.index.database import Database
from researchwiki.llm.client import LLMClient
from researchwiki.qa.acquisition import acquire_evidence
from researchwiki.qa.query import plan_question
from researchwiki.qa.retrieval import retrieve_plan


VARIANTS = {
    "R0": {"scope": "raw", "strategy": "A2", "label": "原文检索（基础 RAG）"},
    "R0k8": {"scope": "raw", "strategy": "A2", "top_k": 8, "label": "原文检索，8 段"},
    "R1": {"scope": "hybrid", "strategy": "A2", "label": "当前默认 A2"},
    "R2": {"scope": "hybrid", "strategy": "A2", "ranking": {"wiki_boost": 0}, "label": "A2，去掉 Wiki 加权"},
    "R3": {"scope": "hybrid", "strategy": "A2", "ranking": {"type_quota": False}, "label": "A2，去掉类型补位"},
    "R4": {"scope": "hybrid", "strategy": "A4", "label": "A4 Wiki 引导"},
    "R5": {"scope": "hybrid", "strategy": "A6", "a6": "fuse", "label": "A6 按分数融合"},
    "R6": {"scope": "hybrid", "strategy": "A6", "a6": "protect_top3", "label": "A6 保护前 3 条"},
    "R6x": {"scope": "hybrid", "strategy": "A6", "a6": "extend", "label": "A6 追加 3 段"},
    "R7": {"route": True, "label": "自动路由"},
    # Original text only (A0). `O2+rr` is the hybrid pool graded by the chat model.
    "O1": {"scope": "raw", "strategy": "A0", "label": "原文检索（BM25）"},
    "O2": {"scope": "raw", "strategy": "A0", "vector": True, "label": "原文混合检索（BM25 + BGE-M3）"},
    "O3": {"scope": "raw", "strategy": "A0", "vector": True, "rerank": "bge", "label": "混合检索 + BGE 重排"},
}

BGE_EMBEDDING, BGE_RERANK = "BAAI/bge-m3", "BAAI/bge-reranker-v2-m3"


def bge_settings(url):
    vector = {"enabled": True, "provider": "local", "model": BGE_EMBEDDING, "base_url": url,
              "include_sources": True, "timeout_seconds": 120, "batch_size": 32}
    rerank = {"enabled": True, "base_url": url, "model": BGE_RERANK, "timeout_seconds": 60, "max_candidates": 40}
    return vector, rerank


class CachedClient(LLMClient):
    """Reuse a reply for an identical prompt and count what was actually sent."""

    def __init__(self, config, cache_path, token_cap):
        super().__init__(config)
        self.cache_path = cache_path
        self.cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
        self.token_cap = token_cap
        self.usage = {"requests": 0, "cached": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
                      "distinct_prompts": 0, "distinct_prompt_chars": 0}
        self.seen = set()

    def generate(self, system, user, temperature=0.1, json_mode=False, *, max_output_tokens=None):
        key = hashlib.sha256(json.dumps([self.model, system, user, json_mode], ensure_ascii=False).encode()).hexdigest()
        if key not in self.seen:
            # Size of what one uncached run sends, whether or not this run had to send it.
            self.seen.add(key)
            self.usage["distinct_prompts"] += 1
            self.usage["distinct_prompt_chars"] += len(system) + len(user)
        if key in self.cache:
            self.usage["cached"] += 1
            self.last_response_meta = {"usage": {}, "cached": True}
            return self.cache[key]
        if self.usage["total_tokens"] >= self.token_cap:
            raise RuntimeError("token cap reached")
        text = super().generate(system, user, temperature, json_mode, max_output_tokens=max_output_tokens)
        usage = (self.last_response_meta or {}).get("usage") or {}
        self.usage["requests"] += 1
        for name in ("prompt_tokens", "completion_tokens", "total_tokens"):
            if type(usage.get(name)) is int:
                self.usage[name] += usage[name]
        self.cache[key] = text
        temporary = self.cache_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.cache, ensure_ascii=False), encoding="utf-8")
        temporary.replace(self.cache_path)
        return text


def gold_sets(paragraphs, question):
    corpus = {row[2] for row in paragraphs}
    found = []
    for annotation in question["answers"]:
        evidence = {text.strip() for text in annotation["answer"].get("evidence") or []
                    if isinstance(text, str) and text.strip()}
        if evidence and evidence <= corpus:
            found.append(evidence)
    return found


def recall(rows, paragraphs, gold):
    covered = covered_paragraphs([span for row in rows for span in row.get("sources") or []], paragraphs)
    return max((len(covered & group) / len(group) for group in gold), default=None)


def configure(base, variant, grader, bge_url=""):
    config = replace(base, retrieval=deepcopy(base.retrieval), qa=dict(base.qa))
    name, graded = (variant[:-3], True) if variant.endswith("+rr") else (variant, False)
    spec = VARIANTS[name]
    config.retrieval["evidence_strategy"] = spec.get("strategy", "A2")
    if spec.get("a6"):
        config.retrieval["a6_preservation"] = spec["a6"]
    if spec.get("ranking"):
        config.retrieval["ranking"] = {**(config.retrieval.get("ranking") or {}), **spec["ranking"]}
    vector, bge_rerank = bge_settings(bge_url)
    if spec.get("vector"):
        config.retrieval["vector"] = vector
    config.retrieval["rerank"] = ({"enabled": True, "provider": "llm", "_client": grader, "max_candidates": 40}
                                  if graded else bge_rerank if spec.get("rerank") == "bge" else {"enabled": False})
    config.qa["knowledge_route"] = bool(spec.get("route"))
    return config, spec


def retrieve(config, spec, database, question, source_id, entry):
    """`plan` replays benchmarks/qasper.py. `product` is the entry the application uses,
    which also resolves the selected paper's title and Wiki aliases into the query plan."""
    trace = []
    top_k = spec.get("top_k", 5)
    if spec.get("route") or entry == "product":
        rows = acquire_evidence(config, database, question, top_k, spec.get("scope", "hybrid"), trace.append,
                                source_ids=[source_id])
    else:
        rows = retrieve_plan(config, database, plan_question(question), top_k, spec["scope"], [source_id], trace.append)
    return rows, trace


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--workspace", type=Path, required=True, help="papers are imported here if missing (basic, offline)")
    parser.add_argument("--start", type=int, default=1)
    parser.add_argument("--count", type=int, default=20)
    parser.add_argument("--variants", nargs="+", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--provider-config", type=Path, default=ROOT)
    parser.add_argument("--cache", type=Path, default=Path("/tmp/rw-grading-cache.json"))
    parser.add_argument("--token-cap", type=int, default=600_000)
    parser.add_argument("--entry", choices=("plan", "product"), default="plan")
    parser.add_argument("--bge-url", default="http://127.0.0.1:8766/v1", help="tools/bge_service.py")
    args = parser.parse_args()
    workspace = args.workspace.resolve()
    if workspace == ROOT or ROOT in workspace.parents:
        raise SystemExit("Use a workspace outside the repository.")
    unknown = [name for name in args.variants if (name[:-3] if name.endswith("+rr") else name) not in VARIANTS]
    if unknown:
        raise SystemExit("Unknown variants: " + ", ".join(unknown))
    dataset = load_dataset(args.dataset)
    selected = iter_questions(dataset, args.start + args.count - 1)[args.start - 1:]
    if len(selected) != args.count:
        raise SystemExit("The dataset does not have that many questions under the selection rule.")
    grader = CachedClient(dict(load_config(args.provider_config).llm), args.cache, args.token_cap)
    if any(name.endswith("+rr") for name in args.variants) and not grader.enabled:
        raise SystemExit("No configured model for passage grading.")
    base = load_config(workspace)
    base.wiki["language"] = "en"
    base.llm = {"provider": "offline", "api_key": ""}
    base.retrieval.update(query_rewrite=False, evidence_selection=False)
    base.retrieval["vector"]["enabled"] = False
    base.qa["paper_reading"] = "off"
    sources, paragraphs = {}, {}
    for paper_id in dict.fromkeys(paper for paper, _ in selected):
        text, paragraphs[paper_id] = paper_text(dataset[paper_id])
        path = workspace / "sources" / (paper_id + ".md")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        sources[paper_id] = hashlib.sha256(path.read_bytes()).hexdigest()
    database = Database(base.db_path) if base.db_path.exists() else None
    missing = [paper for paper, sid in sources.items() if database is None or not database.get_source(sid)]
    if database is not None:
        database.close()
    for paper_id in missing:
        ingest(base, workspace / "sources" / (paper_id + ".md"), quality_mode="basic")
    report = {"dataset_slice": {"start": args.start, "count": args.count}, "workspace": str(workspace),
              "entry": args.entry,
              "imported_now": len(missing), "variants": {}, "cases": []}
    database = Database(base.db_path)
    try:
        if any(VARIANTS[name[:-3] if name.endswith("+rr") else name].get("vector") for name in args.variants):
            from researchwiki.retrieval.vector import sync_vector_index
            started = time.monotonic()
            indexed = sync_vector_index(database, bge_settings(args.bge_url)[0])
            report["vector_index"] = {**indexed, "seconds": round(time.monotonic() - started, 1)}
            print("vector index", json.dumps(report["vector_index"]), flush=True)
            if indexed.get("error"):
                raise SystemExit("The BGE-M3 index is incomplete; is tools/bge_service.py running?")
        for variant in args.variants:
            config, spec = configure(base, variant, grader, args.bge_url)
            rows_out = []
            for offset, (paper_id, question) in enumerate(selected):
                gold = gold_sets(paragraphs[paper_id], question)
                started = time.monotonic()
                rows, trace = retrieve(config, spec, database, question["question"], sources[paper_id], args.entry)
                stage = next((item for item in trace if item.get("stage") == "a6_preservation"), {})
                route = next((item for item in trace if item.get("stage") == "knowledge_route"), {})
                statuses = sorted({item.get("rerank_status") for item in trace
                                   if item.get("stage") == "rerank" and item.get("rerank_status")})
                vector_statuses = sorted({item.get("vector_status") for item in trace
                                          if item.get("stage") == "parallel_retrieval" and item.get("vector_status")})
                gold_union = set().union(*gold) if gold else set()
                rows_out.append({
                    "variant": variant, "index": args.start + offset, "paper": paper_id,
                    "question_id": question["question_id"], "gold_sets": len(gold),
                    "recall_at_5": recall(rows[:5], paragraphs[paper_id], gold),
                    "recall_all": recall(rows, paragraphs[paper_id], gold), "returned": len(rows),
                    "chars": sum(len(str(row.get("content") or "")) for row in rows),
                    "claims": sum(row.get("evidence_type") == "supported_claim" for row in rows),
                    "wiki_found": sum("wiki_guided_original" in (row.get("retrieval_signals") or []) for row in rows),
                    "wiki_candidates": stage.get("wiki_candidates"), "judge": stage.get("judge"),
                    "route": route.get("path"), "rerank": statuses, "vector": vector_statuses,
                    # Per returned passage: the rerank score and whether it covers an annotated paragraph.
                    "passages": [{"rerank": (row.get("ranking_details") or {}).get("rerank"),
                                  "gold": bool(covered_paragraphs(row.get("sources") or [], paragraphs[paper_id])
                                               & gold_union)} for row in rows],
                    "seconds": round(time.monotonic() - started, 3)})
            scored = [row for row in rows_out if row["recall_at_5"] is not None]
            summary = {
                "label": spec["label"] + ("，加模型重排" if variant.endswith("+rr") else ""),
                "n": len(scored),
                "recall_at_5": round(sum(row["recall_at_5"] for row in scored) / len(scored), 4) if scored else None,
                "recall_all": round(sum(row["recall_all"] for row in scored) / len(scored), 4) if scored else None,
                "mean_returned": round(sum(row["returned"] for row in rows_out) / len(rows_out), 2),
                "mean_chars": round(sum(row["chars"] for row in rows_out) / len(rows_out)),
                "claim_seats": sum(row["claims"] for row in rows_out),
                "wiki_found_seats": sum(row["wiki_found"] for row in rows_out),
                "rerank_fallbacks": sum("unavailable_fallback" in row["rerank"] for row in rows_out),
                "vector_fallbacks": sum("unavailable_fallback" in row["vector"] for row in rows_out),
                "mean_seconds": round(sum(row["seconds"] for row in rows_out) / len(rows_out), 3)}
            report["variants"][variant] = summary
            report["cases"].extend(rows_out)
            report["grading_usage"] = dict(grader.usage)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(variant, json.dumps({key: summary[key] for key in (
                "n", "recall_at_5", "recall_all", "mean_returned", "mean_chars", "claim_seats",
                "wiki_found_seats", "rerank_fallbacks", "vector_fallbacks", "mean_seconds")}), flush=True)
    finally:
        database.close()
    print("grading usage", json.dumps(grader.usage), flush=True)


if __name__ == "__main__":
    main()
