"""Run real, private A2/B3 reading trials. The selected checkout supplies the implementation."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
import json
import shutil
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


def raw_only_fixture(config, directory):
    """Create the Bian paper's original index in an isolated database, without compilation."""
    from researchwiki.app import initialize
    from researchwiki.config import load_config
    from researchwiki.index.database import Database
    from researchwiki.parsing.pdf import parse_file

    fixture = load_config(directory)
    if (
        fixture.root == config.root
        or fixture.db_path.resolve() == config.db_path.resolve()
    ):
        raise ValueError("Choose an isolated directory for the original-only fixture")
    original = next((config.root / "raw/papers").glob("8dee*.pdf"))
    sid = hashlib.sha256(original.read_bytes()).hexdigest()
    exists = fixture.db_path.exists()
    initialize(fixture)
    db = Database(fixture.db_path)
    try:
        if exists:
            if (
                not db.count_source_chunks(sid)
                or db.conn.execute("SELECT count(*) FROM papers").fetchone()[0] != 1
                or any(
                    db.conn.execute("SELECT count(*) FROM " + t).fetchone()[0]
                    for t in ("wiki_pages", "links", "graph_nodes", "graph_edges")
                )
            ):
                raise ValueError(
                    "Existing fixture does not match the single original with empty Wiki and graph"
                )
        else:
            main = Database(config.db_path)
            try:
                paper = main.get_paper(sid)
                source = main.get_source(sid)
            finally:
                main.close()
            target = fixture.root / "raw/papers" / (sid + ".pdf")
            shutil.copyfile(original, target)
            doc = parse_file(target)
            db.register_source(
                sid,
                source["original_name"],
                str(target),
                "application/pdf",
                target.stat().st_size,
            )
            db.upsert_paper(
                sid,
                paper["title"],
                paper["authors"],
                paper["year"],
                source["original_name"],
                str(target),
                "INDEXED",
            )
            db.index_source_chunks(
                sid,
                doc.pages,
                doc.parser_version,
                config.retrieval.get("chunking", {}),
                doc.blocks,
                doc.parser_id,
            )
    finally:
        db.close()
    return replace(fixture, llm=config.llm, retrieval=config.retrieval, qa=config.qa)


def run(args):
    sys.path.insert(0, str(args.code.resolve()))
    from benchmarks.answer_policies import Originals, RecordedModel, write_json
    from researchwiki import app
    from researchwiki.config import load_config
    from researchwiki.index.database import Database

    config = load_config(args.root)
    library = config.root
    if args.case == "raw_library":
        config = raw_only_fixture(config, args.raw_library)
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
