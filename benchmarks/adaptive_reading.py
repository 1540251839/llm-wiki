"""Run real, private A2/B3 reading trials. The selected checkout supplies the implementation."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

CASES = {
    "overview": "谣言检测有哪些方法？",
    "knowledge": "如何利用知识图谱进行谣言检测？",
    "bigcn": "Bi-GCN 是怎么做的？",
    "inconsistency": "Inconsistency Matters 用了什么方法？",
    "number": "Ma 的 Weibo 12 小时准确率是多少？",
    "compare": "两篇论文的方法有什么区别？",
    "limitations": "现有方法还有哪些不足？",
    "raw_library": "Bi-GCN 是怎么做的？",
    "no_graph": "如何利用知识图谱进行谣言检测？",
}


def run(args):
    sys.path.insert(0, str(args.code.resolve()))
    from benchmarks.answer_policies import Originals, RecordedModel, write_json
    from researchwiki import app
    from researchwiki.config import load_config
    from researchwiki.index.database import Database

    config = load_config(args.root)
    library = config.root
    if args.case == "raw_library":
        fixture = load_config(args.raw_library)
        config = replace(
            fixture, llm=config.llm, retrieval=config.retrieval, qa=config.qa
        )
    retrieval = dict(config.retrieval, evidence_strategy="A2")
    if args.case == "no_graph":
        # Exercise the normal graph-enabled path on a private SQLite copy with zero edges and nodes.
        destination = args.output / "empty-graph.sqlite"
        destination.parent.mkdir(parents=True, exist_ok=True)
        with (
            sqlite3.connect(config.db_path) as live,
            sqlite3.connect(destination) as clone,
        ):
            live.backup(clone)
            for table in ("graph_edges", "graph_nodes", "links", "graph_runs"):
                clone.execute("DELETE FROM " + table)
        destination.chmod(0o600)
        config = replace(config, database={"path": str(destination.resolve())})
    config = replace(
        config,
        qa=dict(config.qa, answer_policy="augmented", augmented_variant="B3"),
        retrieval=retrieval,
    )
    scope = None
    if args.case == "compare":
        scope = [
            next((library / "raw/papers").glob(prefix + "*.pdf")).stem
            for prefix in ("1fdd", "8dee")
        ]
    calls, candidates = [], []

    class Model(RecordedModel):
        def __init__(self, settings):
            super().__init__(settings)
            calls.append(self.calls)

    original = app._answer_evidence

    def observe(*a, **kw):
        rows = original(*a, **kw)
        candidates.extend(rows)
        return rows

    app.LLMClient, app._answer_evidence = Model, observe
    started = time.monotonic()
    result = app.do_ask_with_metadata(config, CASES[args.case], source_ids=scope)
    duration = time.monotonic() - started
    originals = Originals(library)
    valid = [
        originals.matches(span) for s in result["sources"] for span in s["provenance"]
    ]
    db = Database(config.db_path)
    try:
        counts = {
            t: db.conn.execute("SELECT count(*) FROM " + t).fetchone()[0]
            for t in ("papers", "wiki_pages", "links", "graph_nodes", "graph_edges")
        }
    finally:
        db.close()
    write_json(
        args.output / (args.case + ".json"),
        {
            "question": CASES[args.case],
            "scope": scope,
            "model": config.llm["model"],
            "library": counts,
            "seconds": duration,
            "candidates": candidates,
            "calls": calls,
            "answer": result,
            "located": valid,
        },
    )
    if not all(valid):
        raise ValueError("Original locator failed verification")
    print(
        args.case,
        result["mode"],
        len(result["sources"]),
        round(duration, 1),
        flush=True,
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--code", type=Path, default=Path("."))
    p.add_argument("--root", type=Path, default=Path("."))
    p.add_argument("--raw-library", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--case", choices=CASES)
    args = p.parse_args()
    if args.case:
        run(args)
    else:
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(
                pool.map(
                    lambda k: subprocess.run(
                        [sys.executable, __file__, *sys.argv[1:], "--case", k],
                        check=True,
                    ),
                    CASES,
                )
            )


if __name__ == "__main__":
    main()
