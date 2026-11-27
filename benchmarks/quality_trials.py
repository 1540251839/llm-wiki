"""Replay two frozen held-out comparisons with bounded online generation.

Run each arm in a separate process. --code selects a clean checkout, --library
is an isolated workspace and --settings supplies model settings in memory.
"""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing, contextmanager, nullcontext
from dataclasses import replace
import hashlib
import inspect
import json
from pathlib import Path
import re
import sys
import threading
import time
from unittest.mock import patch
import urllib.request

FIXTURE = Path(__file__).with_name("quality_trials_fixture.json")
DEFAULT_BUDGET = {"requests": 10, "tools": 6, "reads": 12, "source_queries": 128, "tokens": 42000}
LOW_BUDGET = {"requests": 8, "tools": 4, "reads": 8, "source_queries": 64, "tokens": 26000}
CONTEXT_CHARS = 24000


def prepare(library, fixture):
    from researchwiki import app
    from researchwiki.config import load_config

    if library.exists() and any(library.iterdir()):
        raise ValueError("Prepare requires an empty isolated library directory")
    cfg = load_config(library)
    app.initialize(cfg)
    inputs = library / "benchmark-input"
    inputs.mkdir()
    for name, source in fixture["papers"].items():
        content = urllib.request.urlopen(source["url"], timeout=40).read()
        if hashlib.sha256(content).hexdigest() != source["sha256"]:
            raise ValueError(f"Changed source bytes for {name}")
        path = inputs / (name + ".pdf")
        path.write_bytes(content)
        app.ingest(cfg, path, quality_mode="basic")


def resolve(cfg, fixture, case):
    from benchmarks.answer_policies import Originals
    from researchwiki.index.database import Database

    papers = fixture["papers"]
    with closing(Database(cfg.db_path, readonly=True)) as db:
        ids = {p["id"] for p in db.list_papers(page_size=100000)["items"]}
    if ids != {p["sha256"] for p in papers.values()}:
        raise ValueError("Unexpected corpus; use an isolated basic-import library")
    originals = Originals(cfg.root)
    for point in case["points"]:
        a = point["anchor"]
        _, parser, version, pages = originals.read(papers[a["paper"]]["sha256"])
        if parser != fixture["parser"]["id"] or version != fixture["parser"]["version"]:
            raise ValueError("Parser identity changed")
        text = pages[a["page"]][a["start"] : a["end"]]
        if hashlib.sha256(text.encode()).hexdigest() != a["sha256"]:
            raise ValueError("Frozen original anchor changed")
    return originals, [papers[name]["sha256"] for name in case["papers"]]


@contextmanager
def meter(budget):
    """Charge all transport calls, including B3 attribution and query planning.

    Reserve UTF-8 prompt bytes plus framing and max completion tokens before
    dispatch. Concurrent calls cannot spend the same tokens twice. Settle from
    provider usage; keep the reservation if usage is unavailable.
    """
    from researchwiki.llm.client import LLMClient
    from researchwiki.index.database import Database
    from researchwiki.research.runtime import BudgetExceeded

    lock = threading.Lock()
    cost = {"requests": 0, "tokens": 0, "source_queries": 0, "usage_missing": 0}
    reserved = 0
    origin = time.monotonic()
    cost["call_trace"] = []
    generate = LLMClient.generate
    search = Database.search_source_chunks

    def guarded(client, system, user, *args, **options):
        nonlocal reserved
        prompt_bound = len(system.encode()) + len(user.encode()) + 256
        want = options.pop("max_output_tokens", None) or client.max_output_tokens
        with lock:
            available = budget["tokens"] - cost["tokens"] - reserved
            completion = min(want, available - prompt_bound)
            if completion < 1 or cost["requests"] >= budget["requests"]:
                raise BudgetExceeded("benchmark transport budget exhausted")
            hold = prompt_bound + completion
            reserved += hold
            cost["requests"] += 1
            call = {
                "prompt_upper_bound": prompt_bound,
                "output_limit": completion,
                "stage": getattr(client, "stage", "normal"),
                "dispatch_s": time.monotonic() - origin,
            }
            run = getattr(client, "run", None)
            if run is not None and hasattr(run, "submissions"):
                with run.lock:
                    call["workers"] = len(run.decisions)
                    call["other_submissions_reserved"] = len(run.submissions)
            cost["call_trace"].append(call)
        client.last_response_meta = {}
        try:
            return generate(client, system, user, *args, max_output_tokens=completion, **options)
        finally:
            usage = client.last_response_meta.get("usage", {})
            with lock:
                reserved -= hold
                actual = usage.get("total_tokens")
                if actual is None:
                    cost["usage_missing"] += 1
                cost["tokens"] += actual if actual is not None else hold
                call["reported_tokens"] = actual
                call["reported_completion"] = usage.get("completion_tokens")
                call["finish_s"] = time.monotonic() - origin

    def streamed(client, system, user, *args, **kw):
        yield client.generate(system, user, *args, **kw)

    def limited_search(db, *args, **kwargs):
        with lock:
            if cost["source_queries"] >= budget["source_queries"]:
                raise BudgetExceeded("benchmark source-query budget exhausted")
            cost["source_queries"] += 1
        return search(db, *args, **kwargs)

    with (
        patch.object(LLMClient, "generate", guarded),
        patch.object(LLMClient, "stream_generate", streamed),
        patch.object(Database, "search_source_chunks", limited_search),
    ):
        yield cost


def raw_contrast(cfg, run, case, ids, query):
    from researchwiki.index.database import Database
    from researchwiki.qa.engine import answer_events
    from researchwiki.qa.query import answer_profile, classify_research_intent
    from researchwiki.research.runtime import ResearchClient
    from researchwiki.research.tools import ResearchTools, resolve_scope

    question = case["question"]
    with closing(Database(cfg.db_path, readonly=True)) as db:
        catalog = resolve_scope(db, question, ids)
        run.scope = frozenset(ids)
        tools = ResearchTools(cfg, db, run, catalog, "raw")
        tools.call("search_original", {"query": query, "limit": 8})
    intent = classify_research_intent(question)
    opts = {
        **cfg.qa,
        **cfg.retrieval,
        "top_k": 8,
        "qa_variant": "B3",
        "answer_policy": "augmented",
        "source_ids": ids,
        "source_restricted": True,
        "fallback_strategy": "evidence",
        "research_intent": intent,
        "reading_profile": answer_profile(question, {"research_intent": intent}),
    }
    return next(
        e["data"]
        for e in answer_events(
            question, list(run.registry.values()), ResearchClient(cfg, run, "final"), context_config=opts
        )
        if e["event"] == "result"
    )


def source_metrics(rows, fixture, case, originals, ids):
    spans = [p for row in rows for p in (row.get("provenance") or row.get("sources") or [])]
    exact = []
    for point in case["points"]:
        a = point["anchor"]
        owner = fixture["papers"][a["paper"]]["sha256"]
        exact.append(
            any(
                p["source_id"] == owner
                and p["page_number"] == a["page"]
                and max(0, min(a["end"], p["char_end"]) - max(a["start"], p["char_start"]))
                >= (a["end"] - a["start"]) * 0.5
                for p in spans
            )
        )
    papers = sorted({p["source_id"] for p in spans})
    return {
        "anchor_hits": exact,
        "paper_count": len(papers),
        "span_count": len(spans),
        "valid_spans": sum(p["source_id"] in ids and originals.matches(p) for p in spans),
    }


def frozen_dispatch(question, catalog, pair):
    """Shared no-model plan for the independent paper-assignment intervention."""
    groups = [{handle: source} for handle, source in catalog.items()] if pair else [catalog]
    tasks = [
        {"id": i, "goal": question, "query": question, "deliverable": question, "catalog": group}
        for i, group in enumerate(groups, 1)
    ]
    return question, [question], tasks, pair


def trial(args, fixture):
    from benchmarks.answer_policies import write_json
    from researchwiki import app
    from researchwiki.config import load_config
    from researchwiki.qa.verification import answer_body
    from researchwiki.research.runtime import ResearchRun
    from researchwiki.research.supervisor import run_analysis

    case = fixture["cases"][args.case]
    settings, cfg = load_config(args.settings), load_config(args.library)
    cfg = replace(
        cfg,
        llm={**settings.llm, "max_retries": 0, "json_max_retries": 0, "max_output_tokens": 3000},
        qa={**settings.qa, "answer_policy": "augmented", "augmented_variant": "B3"},
        retrieval={
            **settings.retrieval,
            "evidence_strategy": "A2",
            "max_context_chars": CONTEXT_CHARS,
            "vector": {**settings.retrieval.get("vector", {}), "enabled": False},
            "rerank": {**settings.retrieval.get("rerank", {}), "enabled": False},
        },
    )
    if cfg.llm["provider"] != "deepseek":
        raise ValueError("Select the configured DeepSeek provider")
    originals, ids = resolve(cfg, fixture, case)
    budget = LOW_BUDGET if args.arm == "E-low" else DEFAULT_BUDGET
    run_options = {"max_requests": budget["requests"], "max_tools": budget["tools"]}
    if "max_tokens" in inspect.signature(ResearchRun).parameters:
        run_options["max_tokens"] = budget["tokens"]
    run = ResearchRun(cfg, **run_options)
    code_hash = hashlib.sha256()
    for path in sorted((args.code / "researchwiki").rglob("*.py")):
        code_hash.update(str(path.relative_to(args.code)).encode())
        code_hash.update(path.read_bytes())
    started = time.monotonic()
    with meter(budget) as cost:
        if args.arm == "A":
            result = app.do_ask_with_metadata(cfg, case["question"], source_ids=ids)
        elif args.arm.startswith("raw-"):
            query = case["english_query"] if args.arm.endswith("-en") else case["question"]
            result = raw_contrast(cfg, run, case, ids, query)
        else:
            if args.arm != "B" and not set(("single_worker", "coverage", "followup")).issubset(
                inspect.signature(run_analysis).parameters
            ):
                raise ValueError("Selected checkout does not implement all ablations")
            planner = nullcontext()
            if args.arm in {"I-single", "I-pair"}:
                def frozen(config, run, question, catalog, history, scope):
                    return frozen_dispatch(question, catalog, args.arm == "I-pair")

                planner = patch("researchwiki.research.supervisor.make_plan", frozen)
            with planner:
                result = run_analysis(
                    cfg,
                    run,
                    case["question"],
                    source_ids=ids,
                    fixed=args.arm == "B",
                    single_worker=args.arm == "C",
                    coverage=args.arm.startswith("E"),
                    followup="targeted" if args.arm in {"E", "E-low"} else "extension",
                )
    rows = result.get("sources", [])
    cited = set(map(int, re.findall(r"\[(\d+)\]", answer_body(result["answer"]))))
    output = {
        "arm": args.arm,
        "case": args.case,
        "repeat": args.repeat,
        "model": cfg.llm["model"],
        "code_sha256": code_hash.hexdigest(),
        "fixture_sha256": hashlib.sha256(FIXTURE.read_bytes()).hexdigest(),
        "raw_stage_counts": dict(Counter(e.get("stage") for e in result.get("retrieval_trace", []))),
        "budget": budget,
        "context_chars": CONTEXT_CHARS,
        "cost": {**cost, "tools": run.tools, "reads": run.reads},
        "seconds": round(time.monotonic() - started, 2),
        "registry": source_metrics(list(run.registry.values()), fixture, case, originals, ids)
        if args.arm != "A"
        else None,
        "context": source_metrics(rows, fixture, case, originals, ids),
        "cited": source_metrics(
            [s for s in rows if s["citation_index"] in cited], fixture, case, originals, ids
        ),
        "result": result,
    }
    write_json(args.output / f"{args.case}-{args.arm}-r{args.repeat}.json", output)
    print(
        args.case,
        args.arm,
        args.repeat,
        result["mode"],
        {k: v for k, v in cost.items() if k != "call_trace"},
        output["context"],
        flush=True,
    )


def discovery(args, fixture):
    from benchmarks.answer_policies import write_json
    from researchwiki.config import load_config
    from researchwiki.index.database import Database
    from researchwiki.research.runtime import ResearchRun
    from researchwiki.research.tools import ResearchTools, resolve_scope

    cfg = load_config(args.library)
    result = {}
    for key, case in fixture["cases"].items():
        _, targets = resolve(cfg, fixture, case)
        for lang, query in (("zh", case["question"]), ("en", case["english_query"])):
            with closing(Database(cfg.db_path, readonly=True)) as db:
                catalog = resolve_scope(db, query, None)
                run = ResearchRun(cfg)
                run.scope = frozenset(v[0] for v in catalog.values())
                tools = ResearchTools(cfg, db, run, catalog, "hybrid")
                with meter(DEFAULT_BUDGET) as cost:
                    rows = tools.call("search_papers", {"query": query, "limit": 2})["papers"]
                found = [catalog[row["paper"]][0] for row in rows]
            result[key + "-" + lang] = {
                "hits_at_2": len(set(targets) & set(found)),
                "gold": len(targets),
                "returned": found,
                "source_queries": cost["source_queries"],
                "model_requests": cost["requests"],
            }
    write_json(args.output, result)


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--code", type=Path, default=Path.cwd())
    args.add_argument("--library", type=Path, required=True)
    args.add_argument("--settings", type=Path, default=Path.cwd())
    args.add_argument("--output", type=Path)
    args.add_argument("--prepare", action="store_true")
    args.add_argument(
        "--discovery",
        action="store_true",
        help="Read-only all-corpus paper recall at two, with one distractor",
    )
    args.add_argument("--case", choices=("mechanism", "protocol"))
    args.add_argument(
        "--arm",
        choices=(
            "A",
            "B",
            "C",
            "D",
            "E",
            "E-low",
            "E-extension",
            "I-single",
            "I-pair",
            "raw-old",
            "raw-new",
            "raw-old-en",
            "raw-new-en",
        ),
    )
    args.add_argument("--repeat", type=int, default=1)
    a = args.parse_args()
    sys.path.insert(0, str(a.code.resolve()))
    fixture = json.loads(FIXTURE.read_text())
    if a.prepare:
        prepare(a.library, fixture)
    elif a.discovery and a.output is not None:
        discovery(a, fixture)
    elif not a.case or not a.arm or a.output is None:
        args.error("trial requires case, arm and output")
    else:
        trial(a, fixture)


if __name__ == "__main__":
    main()
