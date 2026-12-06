"""Matched original-section trial for extraction. Local artifacts contain copyrighted manuscript text."""

import argparse
import hashlib
import json
import re
import shutil
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from benchmarks.knowledge_extraction import (
    FIXTURE,
    check_anchor,
    evaluate,
    read,
    reference_anchors,
)
from researchwiki.config import load_config
from researchwiki.extraction.document_knowledge import record_document_aliases
from researchwiki.extraction.evidence import verified_details, verify_field_evidence
from researchwiki.extraction.paper import (
    ExtractionChunk,
    _ChunkRunner,
    _claims,
    _merge,
    document_chunks,
)
from researchwiki.llm.client import LLMClient
from researchwiki.models import StructuredPaper
from researchwiki.parsing.registry import document_parser_identity, parse_for_paper


def sha(data):
    return hashlib.sha256(data).hexdigest()


def save(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def document(root, sid):
    records = read(root / "data/extractions" / (sid + ".json"))
    [pdf] = (root / "raw/papers").glob(sid + ".*")
    if sha(pdf.read_bytes()) != sid:
        raise ValueError("Source changed")
    return parse_for_paper(pdf, StructuredPaper.from_dict(records))


def select(chunks, anchors):
    # Prefer well-referenced passages, with the second chunk covering a different
    # page and section when available. Selection does not inspect model outputs.
    def label(chunk):
        sizes = Counter()
        for seg in chunk.segments:
            sizes[seg["section"]] += seg["char_end"] - seg["char_start"]
        return sizes.most_common(1)[0][0]

    def matched(chunk):
        return [
            a
            for a in anchors
            if any(
                s["page"] == a["page"]
                and s["char_start"] <= a["start"]
                and s["char_end"] >= a["end"]
                for s in chunk.segments
            )
        ]

    eligible = [
        c for c in chunks if not re.search("references|bibliography", label(c), re.I)
    ]
    primary = max(eligible, key=lambda c: len(matched(c)))
    others = [c for c in eligible if c != primary]
    secondary = max(
        others,
        key=lambda c: (bool(matched(c)), label(c) != label(primary), len(matched(c))),
    )
    return [
        dict(
            chunk_id=c.chunk_id,
            text=c.text,
            segments=c.segments,
            section=label(c),
            text_sha256=sha(c.text.encode()),
            anchors=matched(c),
        )
        for c in [primary, secondary]
    ]


def freeze(args):
    folder = args.output / "snapshot"
    if (args.output / "manifest.json").exists():
        raise SystemExit("Use a fresh output directory to freeze another snapshot")
    fixture = read(FIXTURE)
    anchors = reference_anchors(fixture)
    sids = sorted({a["source_id"] for a in anchors["all"]})
    manifest = {
        "reference_commit": args.version,
        "fixture_sha256": sha(FIXTURE.read_bytes()),
        "papers": [],
    }
    for sid in sids:
        files = [
            *(args.library / "raw/papers").glob(sid + ".*"),
            args.library / "data/extractions" / (sid + ".json"),
            args.library / "data/claims" / (sid + ".json"),
        ]
        hashes = {}
        for path in files:
            if path.is_file():
                rel = path.relative_to(args.library)
                dest = folder / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, dest)
                hashes[str(rel)] = sha(dest.read_bytes())
        doc = document(folder, sid)
        paper_anchors = [a for a in anchors["all"] if a["source_id"] == sid]
        for row in paper_anchors:
            check_anchor({p.number: p.text for p in doc.pages}, row)
        items = select(document_chunks(doc, 2400), paper_anchors)
        save(args.output / "inputs" / (sid + ".json"), items)
        manifest["papers"].append(
            {
                "source_id": sid,
                "parser": document_parser_identity(doc),
                "files": hashes,
                "inputs": [i["text_sha256"] for i in items],
                "split": next(
                    k
                    for k in ("dev", "holdout")
                    if any(a["source_id"] == sid for a in anchors[k])
                ),
            }
        )
    for rel in ["data/entity_governance.json"]:
        if (args.library / rel).is_file():
            (folder / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(args.library / rel, folder / rel)
    save(args.output / "history.json", evaluate(folder, fixture))
    save(args.output / "manifest.json", manifest)


def run(args):
    manifest = read(args.output / "manifest.json")
    cfg = load_config(args.library).llm
    cfg = dict(cfg, max_output_tokens=6000, json_max_retries=0, max_retries=0)
    client = LLMClient(cfg)
    if not client.enabled or client.provider != "deepseek":
        raise SystemExit("This trial requires the configured DeepSeek connection")
    meta = {
        "version": args.version,
        "provider": client.provider,
        "model": client.model,
        "base_url_sha256": sha(client.base_url.encode()),
        "temperature": 0,
        "section_aware_extraction": args.arm == "section",
        "max_output_tokens": 6000,
        "manifest_sha256": sha((args.output / "manifest.json").read_bytes()),
    }
    dest = args.output / args.arm
    mp = dest / "config.json"
    if mp.exists():
        previous = read(mp)
        # Pre-flag receipts may only be consumed offline in their original named arm.
        if args.replay_only and "section_aware_extraction" not in previous:
            known_versions = {"baseline": "259476e", "section": "259476e+section"}
            if previous.get("version") == known_versions[args.arm]:
                previous["section_aware_extraction"] = args.arm == "section"
        if previous != meta:
            raise SystemExit(
                "Cannot mix model, budget, source, strategy or version between samples"
            )
    save(mp, meta)

    def trial(row):
        sid = row["source_id"]
        doc = document(args.output / "snapshot", sid)
        samples = read(args.output / "inputs" / (sid + ".json"))
        if (
            row["inputs"] != [sha(s["text"].encode()) for s in samples]
            or document_parser_identity(doc) != row["parser"]
        ):
            raise ValueError("Frozen input changed")

        class TrialClient(LLMClient):
            def structured(self, system, user, **kwargs):
                self.prompt_hashes = {
                    "system": sha(system.encode()),
                    "user": sha(user.encode()),
                }
                return super().structured(system, user, **kwargs)

        llm = TrialClient(cfg)
        runner = _ChunkRunner(
            doc,
            llm,
            "extraction",
            "",
            None,
            {"max_split_depth": 0, "section_aware_extraction": args.arm == "section"},
            None,
            len(samples),
        )
        partials, chunks = [], []
        for n, sample in enumerate(samples):
            chunk = ExtractionChunk(
                sample["chunk_id"], sample["text"], sample["segments"]
            )
            path = dest / sid / (str(n) + ".json")
            receipt = read(path) if path.exists() else {}
            if not receipt.get("payload"):
                if args.replay_only:
                    raise ValueError(
                        "Offline replay requires a saved successful response for each sample"
                    )
                start = time.monotonic()
                try:
                    [(child, payload)] = runner.run(chunk)
                    receipt = {"payload": payload, "prompt_hashes": llm.prompt_hashes}
                except Exception as exc:
                    receipt = {
                        "error": type(exc).__name__,
                        "reason": getattr(exc.__cause__, "reason", "request_failed"),
                    }
                history = read(path).get("calls", []) if path.exists() else []
                receipt["calls"] = history + [
                    {
                        "seconds": round(time.monotonic() - start, 2),
                        "usage": llm.last_response_meta.get("usage", {}),
                        "requests": llm.last_response_meta.get(
                            "request_attempts",
                            llm.last_response_meta.get("requests", 1),
                        ),
                        "finish_reason": llm.last_response_meta.get("finish_reason"),
                    }
                ]
                save(path, receipt)
            if "payload" not in receipt:
                print(args.arm, sid[:8], n, receipt.get("reason"), flush=True)
                continue
            p = receipt["payload"]
            part = StructuredPaper.from_dict(p)
            part.claims = _claims(p, chunk, doc)
            part.field_evidence = verify_field_evidence(
                doc, p.get("evidence"), chunk=chunk
            )
            part.knowledge_details = verified_details(
                doc, p.get("knowledge_details"), chunk
            )
            partials.append(part)
            chunks.append(chunk)
        if partials:
            merged = _merge(partials, chunks, llm, doc, 2400)
            merged.source_hash = sid
            record_document_aliases(merged, doc)
            save(dest / sid / "merged.json", merged.to_dict())
        print(args.arm, sid[:8], len(chunks), flush=True)

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        list(pool.map(trial, manifest["papers"]))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["freeze", "run"])
    p.add_argument("--library", required=True, type=Path)
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--version", required=True)
    p.add_argument("--arm", choices=("baseline", "section"), default="baseline")
    p.add_argument(
        "--replay-only",
        action="store_true",
        help="Reprocess saved provider payloads; never send extraction requests",
    )
    p.add_argument("--workers", type=int, default=4, choices=range(1, 9))
    args = p.parse_args()
    if args.action == "freeze":
        freeze(args)
    else:
        run(args)


if __name__ == "__main__":
    main()
