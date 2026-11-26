"""Replay frozen ResearchWiki evidence questions against a read-only local snapshot."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import tempfile
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from statistics import mean
from time import monotonic

from researchwiki.config import load_config
from researchwiki.extraction.experiments import records_for_table
from researchwiki.index.database import Database
from researchwiki.models import StructuredPaper
from researchwiki.parsing.registry import parse_for_paper
from researchwiki.parsing.tables import read_tables
from researchwiki.qa.engine import answer_events
from researchwiki.qa.evidence_strategy import EVIDENCE_STRATEGIES
from researchwiki.qa.query import plan_question
from researchwiki.qa.retrieval import retrieve_plan


def digest(content):
    return hashlib.sha256(content).hexdigest()


def snapshot(config):
    inputs = [config.db_path, config.wiki_root / "manifest.json", config.root / "config.yaml"]
    wal = Path(str(config.db_path) + "-wal")
    if wal.is_file() and wal.stat().st_size:
        inputs.append(wal)
    inputs.extend(sorted((config.root / "raw" / "papers").glob("*")))
    return {p.relative_to(config.root).as_posix(): digest(p.read_bytes()) for p in inputs if p.is_file()}


def implementation_id():
    repo = Path(__file__).resolve().parents[1]
    parts = {str(path.relative_to(repo)): digest(path.read_bytes()) for folder in ("qa", "retrieval", "verification")
             for path in sorted((repo / "researchwiki" / folder).glob("*.py"))}
    parts["benchmark_runner"] = digest(Path(__file__).read_bytes())
    return digest(json.dumps(parts, sort_keys=True).encode())


def verify_fixture(config, cases):
    grouped = defaultdict(list)
    for case in cases:
        if not case["anchors"] and case["type"] != "unanswerable":
            raise ValueError(f'{case["id"]} has no reference evidence')
        for anchor in case["anchors"]:
            grouped[anchor["source_id"]].append((case["id"], anchor))
    verified = 0
    for sid, anchors in grouped.items():
        if not re.fullmatch(r"[0-9a-f]{64}", sid):
            raise ValueError("Invalid fixture source hash")
        paths = list((config.root / "raw" / "papers").glob(sid + ".*"))
        if len(paths) != 1 or digest(content := paths[0].read_bytes()) != sid:
            raise ValueError(f"Missing or changed source {sid}")
        has_text = any("start" in anchor for _, anchor in anchors)
        pages = {}
        if has_text:
            paper_path = config.root / "data" / "extractions" / (sid + ".json")
            paper = StructuredPaper.from_dict(json.loads(paper_path.read_text()))
            pages = {page.number: page.text for page in parse_for_paper(paths[0], paper).pages}
        cells = {}
        if any("experiment_id" in anchor for _, anchor in anchors):
            for table in read_tables(content, sid):
                for record in records_for_table(table):
                    if record["verification_status"] == "located":
                        cells[record["experiment_id"]] = record
        for case_id, anchor in anchors:
            if "experiment_id" in anchor:
                cell = cells.get(anchor["experiment_id"]) or {}
                valid = (cell.get("metric") == anchor["metric"] and cell.get("value") == anchor["value"] and
                         cell["evidence_refs"][0]["page"] == anchor["page"])
            else:
                page = pages.get(anchor["page"], "")
                start, end = anchor["start"], anchor["end"]
                valid = 0 <= start < end <= len(page) and digest(page[start:end].encode()) == anchor["text_sha256"]
            if not valid:
                raise ValueError(f"Invalid reference locator in {case_id} ({sid})")
            verified += 1
    return {"sources": len(grouped), "anchors": verified, "cases": len(cases)}


def matches(anchor, span):
    if not span.get("source_hash_verified") or (span.get("source_id"), span.get("page_number")) != (
            anchor["source_id"], anchor["page"]):
        return False
    overlap = min(anchor["end"], span["char_end"]) - max(anchor["start"], span["char_start"])
    return 2 * overlap >= anchor["end"] - anchor["start"] > 0


def score(anchors, objects, field):
    """Credit a reference only when a single verified span covers at least half of it."""
    ranks = [next((i for i, item in enumerate(objects, 1) if any(matches(a, s) for s in item[field])), None)
             for a in anchors]
    hits = [rank for rank in ranks if rank is not None]
    return {"anchors": len(anchors), "ranks": ranks, "recall": len(hits) / len(anchors),
            "reciprocal_rank": 1 / min(hits) if hits else 0.0}


def replay_strategy(root, cases, strategy, top_k, candidate_budget):
    config = load_config(root)
    config.retrieval.update(query_rewrite=False, evidence_strategy=strategy, graph_expansion=False, experiment_qa=False,
                            evidence_selection=False, vector={"enabled": False}, rerank={"enabled": False},
                            evidence_candidate_budget=candidate_budget)
    db = Database(config.db_path, readonly=True)
    rows, documents = [], {}
    try:
        db.conn.execute("BEGIN")
        aliases = list(db.conn.execute("SELECT a.alias,p.title FROM aliases a JOIN wiki_pages p ON p.id=a.entity_id WHERE p.type<>'paper'"))
        for case in cases:
            started = monotonic()
            row = {k: case[k] for k in ("id", "type", "split")}
            if case["type"] == "experiment":
                # This ablation measures the text retriever. Table cells use a
                # different unit of evidence and are verified separately.
                rows.append({**row, "population": "experiment"})
                continue
            scope = case.get("scope")
            titles = [(db.get_paper(sid) or {})["title"] for sid in scope or ()]
            plan = plan_question(case["question"], titles=titles, aliases=aliases, catalog_titles=titles)
            trace = []
            ranked = retrieve_plan(config, db, plan, top_k, "hybrid", scope, trace.append,
                                   validated_documents=documents)
            opts = {**config.retrieval, "top_k": top_k, "wiki_language": config.wiki_language,
                    "source_ids": [r["source_id"] for r in plan["coverage"]], "evidence_needs": plan.get("evidence_needs", []),
                    "no_method_evidence": any(t.get("reason") == "no_method_evidence" for t in trace)}
            packed, stats = [], {}
            for e in answer_events(plan["standalone_question"], ranked, None, opts):
                if e["event"] == "sources":
                    packed, stats = e["data"]["sources"], e["data"]["context"]
                if e["event"] == "result":
                    mode = e["data"]["mode"]
                    if not stats:
                        stats = e["data"].get("context") or {}
            row.update(mode=mode, retrieved=len(ranked), included=len(packed), used_chars=stats.get("used_chars", 0),
                       page_budget_chars=stats.get("page_budget_chars", 0), seconds=round(monotonic() - started, 3))
            stage = next((t for t in trace if t["stage"] == "retrieval_strategy"), {})
            row["candidates_ranked"] = stage.get("candidates_ranked", 0)
            row["channels"] = stage.get("channels", {})
            row["retry_count"] = stage.get("retry_count", 0)
            if case["type"] == "unanswerable":
                row.update(population="unanswerable", offline_abstained=mode in {"no_evidence", "clarification"})
            else:
                row.update(population="span", retrieved_score=score(case["anchors"], ranked, "sources"),
                           packed_score=score(case["anchors"], packed, "provenance"))
            rows.append(row)
    finally:
        db.close()
    return {"strategy": strategy, "cases": rows, "summary": summarize(rows), "top_k": top_k,
            "candidate_budget": candidate_budget}


def metrics(rows):
    return {label: {"n": len(rows), "recall_at_k": round(mean(r[field]["recall"] for r in rows), 5),
                    "mrr": round(mean(r[field]["reciprocal_rank"] for r in rows), 5)}
            for label, field in (("retrieved", "retrieved_score"), ("packed", "packed_score"))} if rows else {}


def summarize(rows):
    span = [r for r in rows if r["population"] == "span"]
    no = [r for r in rows if r["population"] == "unanswerable"]
    measured = span + no
    channels = Counter()
    for row in measured:
        channels.update(row["channels"])
    return {"counts": dict(Counter(r["population"] for r in rows)), **metrics(span), "channel_totals": dict(channels),
            "by_type": {t: metrics([r for r in span if r["type"] == t]) for t in sorted({r["type"] for r in span})},
            "by_split": {s: metrics([r for r in span if r["split"] == s]) for s in sorted({r["split"] for r in rows})},
            "unanswerable_offline": {"n": len(no), "abstained": sum(r["offline_abstained"] for r in no)},
            "budget": {"n": len(measured), "mean_used_chars": round(mean(r["used_chars"] for r in measured), 1) if measured else None,
                       "over_budget": sum(r["used_chars"] > r["page_budget_chars"] for r in measured)}}


def write_report(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf8", dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            json.dump(report, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.write("\n")
            f.flush()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--fixture", type=Path, default=Path(__file__).with_name("fixtures") / "research-evidence-v1.json")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--strategies", choices=EVIDENCE_STRATEGIES, nargs="+", default=EVIDENCE_STRATEGIES)
    parser.add_argument("--split", choices=("all", "dev", "holdout"), default="all")
    parser.add_argument("--top-k", type=int, choices=range(1, 101), default=5, metavar="1..100")
    parser.add_argument("--candidate-budget", type=int, default=40)
    parser.add_argument("--workers", type=int, default=min(3, os.cpu_count() or 1))
    parser.add_argument("--verify-fixture", action="store_true", help="Check source hashes and original PDF spans/cells, then exit")
    args = parser.parse_args()
    if not args.top_k <= args.candidate_budget <= 100 or args.workers < 1:
        parser.error("Require top-k <= candidate-budget <= 100 and workers >= 1")
    raw = args.fixture.read_bytes()
    fixture = json.loads(raw)
    cases = [row for row in fixture["cases"] if args.split == "all" or row["split"] == args.split]
    if len({r["id"] for r in cases}) != len(cases) or not cases:
        parser.error("Expected nonempty, uniquely identified fixture cases")
    config = load_config(args.workspace)
    before = snapshot(config)
    code = implementation_id()
    checked = verify_fixture(config, cases)
    print(json.dumps({"verified": checked}), flush=True)
    report = {"fixture_sha256": digest(raw), "snapshot_sha256": digest(json.dumps(before, sort_keys=True).encode()),
              "baseline": fixture.get("baseline"), "annotation": fixture.get("annotation"), "verified": checked,
              "split": args.split, "top_k": args.top_k, "candidate_budget": args.candidate_budget,
              "graph": False, "models": False, "experiment_qa": False, "context_chars": config.retrieval.get("max_context_chars"),
              "implementation_sha256": code, "strategies": {}}
    if not args.verify_fixture:
        if not args.output:
            parser.error("--output is required for a replay")
        with ProcessPoolExecutor(max_workers=min(args.workers, len(args.strategies))) as workers:
            futures = [workers.submit(replay_strategy, config.root, cases, s, args.top_k, args.candidate_budget)
                       for s in dict.fromkeys(args.strategies)]
            for future in as_completed(futures):
                result = future.result()
                report["strategies"][result["strategy"]] = result
                print(result["strategy"], result["summary"].get("retrieved"), flush=True)
    if before != snapshot(config) or code != implementation_id():
        raise ValueError("Workspace or retrieval implementation changed during the run; discard this result")
    if args.output:
        write_report(args.output, report)


if __name__ == "__main__":
    main()
