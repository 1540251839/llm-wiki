from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from .app import delete_source, do_ask, do_search, ingest, initialize, parse_only, rebuild
from .config import load_config
from .graph import extract_graph
from .index.database import Database


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="rw", description="Local provenance-aware ResearchWiki")
    parser.add_argument("--root", default=".", help="ResearchWiki workspace root")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create the local workspace")
    parse_cmd = sub.add_parser("parse", help="extract structured paper JSON without writing Wiki pages")
    parse_cmd.add_argument("paper")
    parse_cmd.add_argument("--deep", action="store_true", help="use LLM instead of the default offline metadata extractor")
    preview_cmd = sub.add_parser("chunk-preview", help="preview PDF parsing, tiers and parent-child source chunks without writing")
    preview_cmd.add_argument("paper")
    preview_cmd.add_argument("--backend", default=None, help="optional parser: pymupdf-layout, pymupdf or auto")
    preview_cmd.add_argument("--strategy", choices=("auto", "heading", "heuristic", "recursive", "legacy"), default=None)
    preview_cmd.add_argument("--limit", type=int, default=12, help="maximum number of child excerpts in JSON")

    ingest_cmd = sub.add_parser("ingest", help="import a paper and update the Wiki")
    ingest_cmd.add_argument("paper")
    ingest_cmd.add_argument("--resume", action="store_true", help="re-run an existing/failed import")
    ingest_cmd.add_argument("--fresh", action="store_true", help="ignore old checkpoints and regenerate (may incur API fees)")
    ingest_cmd.add_argument("--quality", choices=("basic", "standard", "high"), default=None, help="basic=offline (default), standard=deep, high=two-pass deep")
    bibliography_cmd = sub.add_parser("refresh-bibliography", help="recheck selected papers' titles, authors and years offline")
    bibliography_cmd.add_argument("source_ids", nargs="+", metavar="SOURCE_ID", help="full SHA-256 of an imported source")
    bibliography_cmd.add_argument("--apply", action="store_true", help="save the changes and refresh the Wiki (default: preview)")
    search_cmd = sub.add_parser("search", help="search indexed Wiki pages")
    search_cmd.add_argument("query")
    search_cmd.add_argument("--top-k", type=int, default=None)
    ask_cmd = sub.add_parser("ask", help="answer a research question")
    ask_cmd.add_argument("question")
    ask_cmd.add_argument("--top-k", type=int, default=None)
    ask_cmd.add_argument("--evidence-scope", choices=("hybrid", "wiki", "raw"), default="hybrid")
    ask_cmd.add_argument("--answer-policy", choices=("augmented", "grounded"), help="override qa.answer_policy for this question")
    synth_cmd = sub.add_parser("synthesize", help="generate or reuse a source-verified review of the papers on a compiled topic")
    synth_cmd.add_argument("topic", help="exact research topic page title")
    sub.add_parser("build", help="rebuild the Wiki index and page links")
    compile_cmd = sub.add_parser("compile", help="compile cached paper extractions into traceable Wiki pages")
    compile_cmd.add_argument("--claim-report", action="store_true", help="include each previously supported or reviewed claim and its current verification")
    compile_cmd.add_argument("--dry-run", action="store_true", help="inspect inputs and planned changes without writing")
    sub.add_parser("graph", help="rebuild the deterministic graph contract")
    jobs_cmd = sub.add_parser("jobs", help="list persistent ingestion jobs")
    jobs_cmd.add_argument("--status", default="")
    reviews_cmd = sub.add_parser("reviews", help="list open quality reviews")
    reviews_cmd.add_argument("--status", default="OPEN")
    delete_cmd = sub.add_parser("delete", help="move one source and generated-only pages to workspace trash")
    delete_cmd.add_argument("source_id")
    delete_cmd.add_argument("--yes", action="store_true", help="confirm the recoverable deletion")
    delete_cmd.add_argument("--keep-raw", action="store_true", help="leave the immutable raw copy in place")
    web_cmd = sub.add_parser("web", help="start the local API and browser workbench")
    web_cmd.add_argument("--host", default="127.0.0.1")
    web_cmd.add_argument("--port", type=int, default=8000)
    web_cmd.add_argument("--reload", action="store_true", help="reload when Python or Web assets change")
    return parser


def main(argv: Any = None) -> None:
    args = _parser().parse_args(argv)
    config = load_config(args.root)
    try:
        if args.command == "init":
            paths = initialize(config)
            print("Initialized ResearchWiki in " + str(config.root))
            for key, value in paths.items():
                print(f"  {key}: {value}")
        elif args.command == "parse":
            print(json.dumps(parse_only(config, args.paper, mode="standard" if args.deep else "basic").to_dict(), ensure_ascii=False, indent=2))
        elif args.command == "chunk-preview":
            from .parsing.pdf import parse_file
            from .index.source_text import chunk_settings, source_chunks, _heading_hints
            from .index.adaptive_chunker import SplitConfig, split_parent_child
            document = parse_file(args.paper, backend=args.backend or config.parser.get("backend"))
            options = dict(config.retrieval.get("chunking") or {})
            if args.strategy is not None:
                options["strategy"] = args.strategy
            settings = chunk_settings(options)
            rows = list(source_chunks(document.pages, blocks=document.blocks, **settings))
            tiers = []
            for page in document.pages:
                if settings["strategy"] == "legacy":
                    tiers.append({"page": page.number, "selected_tier": "legacy",
                                  "tier_chain": ["legacy"], "rejected": []})
                    continue
                hints = _heading_hints(page.text, document.blocks, page.number)
                _, _, trace = split_parent_child(
                    page.text,
                    SplitConfig(settings["parent_chars"], settings["overlap_chars"], settings["strategy"]),
                    SplitConfig(settings["child_chars"], settings["child_chars"] // 5, settings["strategy"]),
                    hints,
                )
                tiers.append({"page": page.number, **trace.to_dict()})
            print(json.dumps({
                "parser_id": document.parser_id,
                "parser_version": document.parser_version,
                "settings": settings,
                "diagnostics": tiers,
                "child_count": len(rows),
                "parent_count": len({(row["page_number"], row["parent_index"]) for row in rows}),
                "chunks": [{key: row.get(key) for key in
                            ("page_number", "chunk_index", "char_start", "char_end", "section",
                             "context_header", "splitter_tier", "parent_index", "content")}
                           for row in rows[:max(0, min(args.limit, 100))]],
            }, ensure_ascii=False, indent=2))
        elif args.command == "ingest":
            result = ingest(config, args.paper, resume=args.resume or args.fresh,
                            quality_mode=args.quality, force_refresh=args.fresh)
            if result["status"] == "already_exists":
                print("Already exists: " + str(result["title"]))
            else:
                print("Indexed: " + str(result["title"]))
                print("Paper: " + str(result["paper_path"]))
                for path in result["entity_paths"]:
                    print("Entity: " + path)
        elif args.command == "refresh-bibliography":
            from .extraction.metadata_refresh import refresh_bibliography

            report = refresh_bibliography(config, args.source_ids, apply=args.apply)
            summary = {key: report[key] for key in ("status", "source_count", "changed_count", "model_requests")}
            summary["items"] = [
                {key: item[key] for key in ("source_id", "old", "new", "changed")}
                for item in report["items"]
            ]
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        elif args.command == "search":
            results = do_search(config, args.query, args.top_k)
            if not results:
                print("No results.")
            for index, result in enumerate(results, 1):
                print(f"{index}. [{result['type']}] {result['title']} — {result['path']}")
        elif args.command == "ask":
            print(do_ask(config, args.question, args.top_k, evidence_scope=args.evidence_scope, answer_policy=args.answer_policy))
        elif args.command == "synthesize":
            from .extraction.synthesis import synthesize_compiled_topic
            from .compilation import CompilationService
            value = synthesize_compiled_topic(config, args.topic)
            report = CompilationService(config).run()
            if report["status"] != "succeeded":
                raise RuntimeError("Topic synthesis was cached but compilation failed: " + str(report.get("diagnostics")))
            rebuild(config)
            print(json.dumps({"topic": args.topic, "summary": value}, ensure_ascii=False, indent=2))
        elif args.command == "build":
            stats = rebuild(config)
            print(f"Built index: {stats['pages']} pages, {stats['links']} links, {stats['stale']} stale pages removed")
        elif args.command == "compile":
            from .compilation import CompilationService
            service = CompilationService(config)
            report = service.inventory(claim_report=args.claim_report) if args.dry_run else service.run(claim_report=args.claim_report)
            if not args.dry_run and report.get("status") == "succeeded":
                report["index"] = rebuild(config)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            if report.get("status") in {"failed", "blocked"}:
                raise SystemExit(1)
        elif args.command == "graph":
            database = Database(config.db_path)
            try:
                print(json.dumps(extract_graph(database, wiki_root=config.wiki_root), ensure_ascii=False, indent=2))
            finally:
                database.close()
        elif args.command == "jobs":
            database = Database(config.db_path)
            try:
                print(json.dumps(database.list_ingest_jobs(status=args.status), ensure_ascii=False, indent=2))
            finally:
                database.close()
        elif args.command == "reviews":
            database = Database(config.db_path)
            try:
                print(json.dumps(database.list_reviews(status=args.status), ensure_ascii=False, indent=2))
            finally:
                database.close()
        elif args.command == "delete":
            if not args.yes:
                raise ValueError("deletion is recoverable but requires --yes")
            print(json.dumps(delete_source(config, args.source_id, delete_raw=not args.keep_raw), ensure_ascii=False, indent=2))
        elif args.command == "web":
            try:
                import uvicorn
            except ImportError as exc:
                raise RuntimeError("Web dependencies are missing; run: pip install -e .") from exc
            print(f"ResearchWiki Web: http://{args.host}:{args.port}")
            if args.reload:
                os.environ["RESEARCHWIKI_ROOT"] = str(config.root)
                uvicorn.run(
                    "researchwiki.web.server:create_server_app",
                    factory=True,
                    host=args.host,
                    port=args.port,
                    reload=True,
                )
            else:
                from .web import create_app

                uvicorn.run(create_app(config.root), host=args.host, port=args.port)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print("Error: " + str(exc), file=sys.stderr)
        raise SystemExit(1)
