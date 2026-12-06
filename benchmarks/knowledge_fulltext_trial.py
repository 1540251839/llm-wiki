"""Run standard full-document extraction on a frozen section-trial corpus, using the imported implementation."""

import argparse
import hashlib
import json
import shutil
import time
from collections import Counter
from contextlib import ExitStack
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from researchwiki.config import load_config
from researchwiki.extraction.basic import extract_basic
from researchwiki.extraction.checkpoints import digest, summarize_checkpoints
from researchwiki.extraction.paper import enrich_paper
from researchwiki.llm.client import LLMClient
from researchwiki.models import StructuredPaper
from researchwiki.parsing.registry import document_parser_identity, parse_for_paper
from researchwiki.verification.claims import verify_paper


def link_frozen_sources(snapshot, output):
    # The offline scorer needs the same immutable originals and entity policy in each arm.
    folder = output / "raw"
    folder.mkdir(parents=True, exist_ok=True)
    papers = folder / "papers"
    if not papers.exists():
        papers.symlink_to(snapshot / "raw/papers", target_is_directory=True)
    if papers.resolve() != (snapshot / "raw/papers").resolve():
        raise ValueError("Full-text run belongs to another corpus")
    policy = snapshot / "data/entity_governance.json"
    if policy.is_file():
        local = output / "data/entity_governance.json"
        local.parent.mkdir(parents=True, exist_ok=True)
        if local.exists() and local.read_bytes() != policy.read_bytes():
            raise ValueError("Entity policy changed")
        if not local.exists():
            shutil.copyfile(policy, local)


def checkpoint_inventory(folder):
    return {
        str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(folder.glob("*/*.json"))
    }


def run(corpus, output, library, workers, section_aware=False, replay_from=None):
    config = load_config(library)
    manifest = json.loads((corpus / "manifest.json").read_bytes())
    snapshot = corpus / "snapshot"
    settings = dict(
        config.llm, json_max_retries=1, max_retries=1, max_output_tokens=8192
    )
    if replay_from:
        settings["api_key"] = "offline-replay"
    probe = LLMClient(settings)
    if not probe.enabled or probe.provider != "deepseek":
        raise ValueError("Configured DeepSeek key required")
    if replay_from and (
        output == replay_from
        or replay_from in output.parents
        or output in replay_from.parents
    ):
        raise ValueError("Keep the replay and original response directories separate")
    if output == library or output == snapshot or output == corpus:
        raise ValueError("Choose a dedicated output folder")
    output.mkdir(parents=True, exist_ok=True)
    link_frozen_sources(snapshot, output)
    package = Path(__import__("researchwiki").__file__).parent
    version = digest(
        {
            str(p.relative_to(package)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(package.rglob("*.py"))
        }
    )
    contract = {
        "implementation": version,
        "fixture": digest(manifest),
        "model": probe.model,
        "provider": probe.provider,
        "endpoint_hash": digest(probe.base_url),
        "chunk_chars": 12000,
        "output_tokens": 8192,
        "language": config.wiki_language,
        "retries": [1, 1],
    }
    contract["section_aware_extraction"] = section_aware
    if replay_from:
        source_contract = json.loads((replay_from / "contract.json").read_bytes())
        for key in (
            "fixture",
            "model",
            "provider",
            "endpoint_hash",
            "chunk_chars",
            "output_tokens",
            "language",
            "retries",
        ):
            if source_contract.get(key) != contract[key]:
                raise ValueError("Replay contract mismatch: " + key)
        source_files = checkpoint_inventory(replay_from / "checkpoints")
        if not source_files:
            raise ValueError("Missing source checkpoints")
        contract.update(
            replay_checkpoint_fingerprint=digest(source_files),
            replay_source_implementation=source_contract["implementation"],
        )
    contract_file = output / "contract.json"
    if contract_file.exists() and json.loads(contract_file.read_bytes()) != contract:
        raise ValueError("Run inputs changed. Choose another output directory.")
    contract_file.write_text(json.dumps(contract, indent=2))

    if replay_from:
        copied = output / "checkpoints"
        if not copied.exists():
            shutil.copytree(replay_from / "checkpoints", copied)
        if checkpoint_inventory(copied) != source_files:
            raise ValueError("Copied checkpoint fingerprint differs")

    def process(row):
        sid = row["source_id"]
        cache = output / "data" / "extractions" / (sid + ".json")
        receipt = output / "receipts" / (sid + ".json")
        if (
            cache.is_file()
            and receipt.is_file()
            and json.loads(receipt.read_bytes()).get("status") == "ok"
        ):
            return True
        path = next((snapshot / "raw/papers").glob(sid + ".*"))
        if hashlib.sha256(path.read_bytes()).hexdigest() != sid:
            raise ValueError("Frozen source changed")
        old = StructuredPaper.from_dict(
            json.loads((snapshot / "data/extractions" / (sid + ".json")).read_bytes())
        )
        doc = parse_for_paper(path, old)
        if document_parser_identity(doc) != row["parser"]:
            raise ValueError("Parser changed")
        record = {
            "source_id": sid,
            "pages": len(doc.pages),
            "characters": sum(len(p.text) for p in doc.pages),
            "requests": 0,
            "tokens": 0,
        }
        started = time.monotonic()
        replay_events = Counter()

        def progress(event):
            if replay_from:
                replay_events[event["status"]] += 1

        class Meter(LLMClient):
            def structured(self, *args, **kwargs):
                if replay_from:
                    raise RuntimeError(
                        "Replay needs a missing or incompatible model response"
                    )
                try:
                    return super().structured(*args, **kwargs)
                finally:
                    meta = self.last_response_meta
                    record["requests"] += meta.get("request_attempts", 0)
                    record["tokens"] += (meta.get("usage_totals") or {}).get(
                        "total_tokens", 0
                    )

        try:
            paper = enrich_paper(
                doc,
                extract_basic(doc, path, workspace_root=snapshot, source_hash=sid),
                Meter(settings),
                source_path=path,
                quality_mode="standard",
                language=config.wiki_language,
                checkpoint_dir=output / "checkpoints" / sid,
                progress_callback=progress,
                options={
                    "max_chunk_chars": 12000,
                    "section_aware_extraction": section_aware,
                },
            )
            if replay_from:
                local = summarize_checkpoints(output / "checkpoints" / sid)
                if (
                    local["invalid"]
                    or local["completed"]["extraction"] != replay_events["cached"]
                    or local["split_plans"] != replay_events["resuming_split"]
                    or replay_events["started"]
                ):
                    raise ValueError(
                        "Did not exactly reuse all saved responses and split instructions"
                    )
                record.update(
                    replayed_results=replay_events["cached"],
                    replayed_splits=replay_events["resuming_split"],
                )
            paper.source_hash = sid
            bundle = verify_paper(paper, doc, sid)
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(paper.to_dict(), ensure_ascii=False))
            claim_file = output / "data/claims" / cache.name
            claim_file.parent.mkdir(parents=True, exist_ok=True)
            claim_file.write_text(json.dumps(bundle, ensure_ascii=False))
            record.update(
                status="ok",
                chunks=paper.extraction_meta.get("chunk_count"),
                details=len(paper.knowledge_details),
            )
        except Exception as exc:
            record.update(
                status="failed",
                error=type(exc).__name__,
                replay_events=dict(replay_events),
            )
        record["seconds"] = round(time.monotonic() - started, 2)
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text(json.dumps(record))
        print(
            sid[:8], record["status"], record["requests"], record["tokens"], flush=True
        )
        return record["status"] == "ok"

    with ExitStack() as stack:
        if replay_from:
            # Block actual networking even if a future extraction stage adds another client.
            for entry in (
                "socket.socket.connect",
                "socket.socket.connect_ex",
                "socket.create_connection",
                "socket.getaddrinfo",
            ):
                stack.enter_context(
                    patch(
                        entry,
                        side_effect=RuntimeError("Network disabled for exact replay"),
                    )
                )
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=workers))
        if not all(list(pool.map(process, manifest["papers"]))):
            raise RuntimeError(
                "Full extraction failed. Inspect the safe per-paper receipts."
            )
    if replay_from and checkpoint_inventory(output / "checkpoints") != source_files:
        raise ValueError("Replay changed the response cache")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("corpus", "output", "library"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--workers", default=2, type=int, choices=range(1, 5))
    parser.add_argument(
        "--section-aware",
        action="store_true",
        help="Run the optional section-specific extraction prompts",
    )
    parser.add_argument(
        "--replay-from",
        type=Path,
        help="Reapply local postprocessing to matching checkpoints with networking disabled",
    )
    args = parser.parse_args()
    run(
        args.corpus.resolve(),
        args.output.resolve(),
        args.library.resolve(),
        args.workers,
        args.section_aware,
        args.replay_from.resolve() if args.replay_from else None,
    )
