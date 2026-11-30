"""Replay the frozen cross-paper evidence questions with named retrieval settings.

Scoring and question planning are imported from research_evidence.py, so a
variant differs from the published A0–A5 replays only in the settings listed
here. Passage grading by the chat model is optional and cached by prompt.
"""
import argparse
import json
import sys
from pathlib import Path
from statistics import mean
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "benchmarks"))

from qasper_variants import CachedClient, bge_settings
from research_evidence import score, snapshot, verify_fixture
from researchwiki.config import load_config
from researchwiki.index.database import Database
from researchwiki.qa.query import plan_question
from researchwiki.qa.retrieval import retrieve_plan


VARIANTS = {
    "raw": {"evidence_strategy": "A0", "label": "原文检索 A0"},
    "raw8": {"evidence_strategy": "A0", "top_k": 8, "label": "原文检索，8 段"},
    "raw-cover": {"evidence_strategy": "A5", "scope": "raw", "label": "原文检索，按要点覆盖并补查一次"},
    "A2": {"evidence_strategy": "A2", "label": "当前默认 A2"},
    "A4": {"evidence_strategy": "A4", "label": "A4 Wiki 引导"},
    "A5": {"evidence_strategy": "A5", "label": "A5 补查缺失要点"},
    "A6": {"evidence_strategy": "A6", "a6_preservation": "protect_top3", "label": "A6 保护前 3 条"},
    "A6-fuse": {"evidence_strategy": "A6", "a6_preservation": "fuse", "label": "A6 按分数融合"},
    "A6-extend": {"evidence_strategy": "A6", "a6_preservation": "extend", "label": "A6 追加 3 段"},
    "A6-supported": {"evidence_strategy": "A6", "a6_preservation": "protect_top3", "a6_claim_anchors": "supported",
                     "label": "A6，只用 supported 论断的位置"},
    "A6-names": {"evidence_strategy": "A6", "a6_preservation": "protect_top3", "a6_claim_anchors": "off",
                 "label": "A6，只用页面名称和别名"},
    # Original text only, planned without Wiki aliases as the application does for A0.
    # `O2+rr` is the hybrid pool graded by the chat model.
    "O1": {"evidence_strategy": "A0", "scope": "raw", "aliases": False, "label": "原文检索（BM25）"},
    "O2": {"evidence_strategy": "A0", "scope": "raw", "aliases": False, "vector": True,
           "label": "原文混合检索（BM25 + BGE-M3）"},
    "O3": {"evidence_strategy": "A0", "scope": "raw", "aliases": False, "vector": True, "rerank": "bge",
           "label": "混合检索 + BGE 重排"},
}


def replay(root, cases, name, grader, bge_url):
    graded = name.endswith("+rr")
    spec = dict(VARIANTS[name[:-3] if graded else name])
    label, top_k, evidence_scope = spec.pop("label"), spec.pop("top_k", 5), spec.pop("scope", "hybrid")
    use_aliases, use_vector, reranker = spec.pop("aliases", True), spec.pop("vector", False), spec.pop("rerank", None)
    vector, bge_rerank = bge_settings(bge_url)
    config = load_config(root)
    config.retrieval.update(query_rewrite=False, graph_expansion=False, experiment_qa=False, evidence_selection=False,
                            vector=vector if use_vector else {"enabled": False}, evidence_candidate_budget=40, **spec)
    config.retrieval["rerank"] = ({"enabled": True, "provider": "llm", "_client": grader, "max_candidates": 40}
                                  if graded else bge_rerank if reranker == "bge" else {"enabled": False})
    database = Database(config.db_path, readonly=True)
    rows, documents = [], {}
    try:
        database.conn.execute("BEGIN")
        aliases = list(database.conn.execute(
            "SELECT a.alias,p.title FROM aliases a JOIN wiki_pages p ON p.id=a.entity_id WHERE p.type<>'paper'")) \
            if use_aliases else []
        for case in cases:
            if case["type"] in {"experiment", "unanswerable"}:
                continue
            scope = case.get("scope")
            titles = [(database.get_paper(sid) or {})["title"] for sid in scope or ()]
            plan = plan_question(case["question"], titles=titles, aliases=aliases, catalog_titles=titles)
            trace, started = [], monotonic()
            ranked = retrieve_plan(config, database, plan, top_k, evidence_scope, scope, trace.append,
                                   validated_documents=documents)
            stage = next((item for item in trace if item.get("stage") == "a6_preservation"), {})
            outside = [span["source_id"] for row in ranked for span in row["sources"]
                       if scope is not None and span["source_id"] not in scope]
            rows.append({"id": case["id"], "type": case["type"], "split": case["split"],
                         "papers": len({anchor["source_id"] for anchor in case["anchors"]}),
                         "at_5": score(case["anchors"], ranked[:5], "sources"),
                         "all": score(case["anchors"], ranked, "sources"), "returned": len(ranked),
                         "chars": sum(len(str(row.get("content") or "")) for row in ranked),
                         "claims": sum(row.get("evidence_type") == "supported_claim" for row in ranked),
                         "wiki_found": sum("wiki_guided_original" in (row.get("retrieval_signals") or []) for row in ranked),
                         "judge": stage.get("judge"), "out_of_scope": len(outside),
                         "rerank": sorted({item.get("rerank_status") for item in trace
                                           if item.get("stage") == "rerank" and item.get("rerank_status")}),
                         "vector": sorted({item.get("vector_status") for item in trace
                                           if item.get("stage") == "parallel_retrieval" and item.get("vector_status")}),
                         # Per returned passage: the rerank score and whether it covers a reference anchor.
                         "passages": [{"rerank": (row.get("ranking_details") or {}).get("rerank"),
                                       "gold": score(case["anchors"], [row], "sources")["recall"] > 0} for row in ranked],
                         "seconds": round(monotonic() - started, 3)})
    finally:
        database.close()

    def part(selected, field="at_5"):
        return {"n": len(selected), "recall": round(mean(row[field]["recall"] for row in selected), 4),
                "mrr": round(mean(row[field]["reciprocal_rank"] for row in selected), 4)} if selected else {"n": 0}

    summary = {"label": label + ("，加模型重排" if graded else ""), "top_k": top_k, "at_5": part(rows), "all": part(rows, "all"),
               "dev": part([row for row in rows if row["split"] == "dev"]),
               "holdout": part([row for row in rows if row["split"] == "holdout"]),
               "multi_paper": part([row for row in rows if row["papers"] > 1]),
               "by_type": {kind: part([row for row in rows if row["type"] == kind])
                           for kind in sorted({row["type"] for row in rows})},
               "mean_returned": round(mean(row["returned"] for row in rows), 2),
               "mean_chars": round(mean(row["chars"] for row in rows)),
               "claim_seats": sum(row["claims"] for row in rows), "wiki_found_seats": sum(row["wiki_found"] for row in rows),
               "out_of_scope": sum(row["out_of_scope"] for row in rows),
               "rerank_fallbacks": sum("unavailable_fallback" in row["rerank"] for row in rows),
               "vector_fallbacks": sum("unavailable_fallback" in row["vector"] for row in rows),
               "mean_seconds": round(mean(row["seconds"] for row in rows), 3)}
    return {"summary": summary, "cases": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True, help="a copy of the library; opened read-only")
    parser.add_argument("--fixture", type=Path, default=ROOT / "benchmarks/fixtures/research-evidence-v1.json")
    parser.add_argument("--variants", nargs="+", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--provider-config", type=Path, default=ROOT)
    parser.add_argument("--cache", type=Path, default=Path("/tmp/rw-grading-cache.json"))
    parser.add_argument("--token-cap", type=int, default=600_000)
    parser.add_argument("--split", choices=("all", "dev", "holdout"), default="all")
    parser.add_argument("--bge-url", default="http://127.0.0.1:8766/v1", help="tools/bge_service.py")
    parser.add_argument("--index-vectors", action="store_true",
                        help="build the BGE-M3 index in the copy before the read-only replay")
    args = parser.parse_args()
    workspace = args.workspace.resolve()
    if workspace == ROOT or ROOT in workspace.parents:
        raise SystemExit("Replay a copy of the library, not the working library.")
    unknown = [name for name in args.variants if (name[:-3] if name.endswith("+rr") else name) not in VARIANTS]
    if unknown:
        raise SystemExit("Unknown variants: " + ", ".join(unknown))
    cases = json.loads(args.fixture.read_text(encoding="utf-8"))["cases"]
    config = load_config(workspace)
    if args.index_vectors:
        from researchwiki.retrieval.vector import sync_vector_index
        database = Database(config.db_path)
        try:
            started = monotonic()
            indexed = sync_vector_index(database, bge_settings(args.bge_url)[0])
        finally:
            database.close()
        print("vector index", json.dumps({**indexed, "seconds": round(monotonic() - started, 1)}), flush=True)
        if indexed.get("error"):
            raise SystemExit("The BGE-M3 index is incomplete; is tools/bge_service.py running?")
    before = snapshot(config)
    print(json.dumps({"verified": verify_fixture(config, cases)}), flush=True)
    cases = [case for case in cases if args.split == "all" or case["split"] == args.split]
    grader = CachedClient(dict(load_config(args.provider_config).llm), args.cache, args.token_cap)
    if any(name.endswith("+rr") for name in args.variants) and not grader.enabled:
        raise SystemExit("No configured model for passage grading.")
    report = json.loads(args.output.read_text(encoding="utf-8")) if args.output.exists() else {"variants": {}}
    if report.setdefault("split", args.split) != args.split:
        raise SystemExit("This output file holds another split.")
    for name in args.variants:
        result = replay(workspace, cases, name, grader, args.bge_url)
        report["variants"][name] = result
        report["grading_usage"] = dict(grader.usage)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        summary = result["summary"]
        print(name, json.dumps({"at_5": summary["at_5"].get("recall"), "all": summary["all"].get("recall"),
                                "dev": summary["dev"].get("recall"), "holdout": summary["holdout"].get("recall"),
                                "multi_paper": summary["multi_paper"].get("recall"),
                                "returned": summary["mean_returned"], "chars": summary["mean_chars"],
                                "wiki_seats": summary["wiki_found_seats"], "claim_seats": summary["claim_seats"],
                                "out_of_scope": summary["out_of_scope"], "fallbacks": summary["rerank_fallbacks"]}), flush=True)
    if before != snapshot(config):
        raise SystemExit("The workspace changed during the replay; discard this result.")
    print("grading usage", json.dumps(grader.usage), flush=True)


if __name__ == "__main__":
    main()
