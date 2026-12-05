"""Offline extraction/identity/relation evaluation on immutable paper snapshots.

The existing research-evidence fixture supplies partial source anchors, NOT
exhaustive entity/relation annotations. Optional separately reviewed gold
labels enable exact-match precision/recall/F1 only for complete populations.
No model calls, cache writes, compilation, or corpus downloads.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

from researchwiki.config import load_config
from researchwiki.extraction.document_knowledge import (
    KINDS, name_key, resolve_paper_entity, validated_document_aliases,
)
from researchwiki.extraction.evidence import DETAIL_FIELDS
from researchwiki.graph.roles import claim_endpoints, claim_relations
from researchwiki.models import StructuredPaper
from researchwiki.parsing.registry import document_parser_identity, parse_for_paper
from researchwiki.relations import allowed_relation
from researchwiki.verification.claims import ClaimsService, is_current_support, verify_paper
from researchwiki.wiki.entities import load_entity_registry

FIXTURE = Path(__file__).parent / "fixtures" / "research-evidence-v1.json"
FAMILIES = {"mentions": 2, "entities": 2, "aliases": 3, "relations": 5, "details": 3}
HASH = re.compile(r"[0-9a-f]{64}\Z")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def reference_anchors(fixture):
    """Preserve the old split; count unique text spans, not question repetitions."""
    result = defaultdict(dict)
    for case in fixture["cases"]:
        split = case.get("split", "unspecified")
        for anchor in case["anchors"]:
            if "start" not in anchor:  # Physical table cells are a different task.
                continue
            sid = anchor["source_id"]
            key = (sid, anchor["page"], anchor["start"], anchor["end"], anchor["text_sha256"])
            for label in {"all", split}:
                result[label][key] = anchor
    return {label: list(values.values()) for label, values in sorted(result.items())}


def check_anchor(pages, anchor):
    number, start, end = (anchor.get(k) for k in ("page", "start", "end"))
    if (any(type(v) is not int for v in (number, start, end))
            or number not in pages or not 0 <= start < end <= len(pages[number])
            or digest(pages[number][start:end].encode()) != anchor.get("text_sha256")):
        raise ValueError("Invalid reference anchor: " + str((number, start, end)))
    return number, start, end


def _span(document, evidence, *, located_detail=False):
    if not isinstance(evidence, dict):
        return None
    if located_detail and evidence.get("status") != "quote_matched":
        return None
    identity = document_parser_identity(document)
    if any(evidence.get(k) != v for k, v in identity.items()):
        return None
    number = evidence.get("page_number", evidence.get("page"))
    a, b = evidence.get("char_start"), evidence.get("char_end")
    quote = evidence.get("quote")
    if any(type(v) is not int for v in (number, a, b)):
        return None
    page = next((p for p in document.pages if p.number == number), None)
    if page is None or not 0 <= a < b <= len(page.text) or page.text[a:b] != quote:
        return None
    return number, a, b


def _key(family, values):
    if (not isinstance(values, (tuple, list)) or len(values) != FAMILIES[family]
            or any(not isinstance(v, str) or not v.strip() for v in values)):
        raise ValueError("Invalid " + family + " key")
    if family in {"mentions", "entities", "aliases"}:
        if values[0] not in KINDS:
            raise ValueError("Invalid entity type")
    if family == "relations":
        if not allowed_relation(values[2], values[0], values[3]):
            raise ValueError("Invalid relation schema")
        return values[0], name_key(values[1]), values[2], values[3], name_key(values[4])
    if family == "details":
        if values[2] not in DETAIL_FIELDS.get(values[0], {}):
            raise ValueError("Invalid detail field")
        return values[0], name_key(values[1]), values[2]
    return tuple([values[0], *(name_key(v) for v in values[1:])])


def mention_keys(paper):
    mentions = set()
    for kind, values in (("method", paper.methods), ("dataset", paper.datasets), ("topic", paper.topics)):
        for value in values:
            name = value if isinstance(value, str) else value.name
            if isinstance(name, str) and name.strip():
                mentions.add((kind, name))
    for claim in paper.claims:
        for entity in claim.get("entities") or []:
            if (isinstance(entity, dict) and entity.get("type") in KINDS
                    and isinstance(entity.get("name"), str) and entity["name"].strip()):
                mentions.add((entity["type"], entity["name"]))
    return mentions


def predictions(paper, document, bundle, registry):
    """Evaluate current verifier and source-local identity, before page limits."""
    aliases = validated_document_aliases(paper, document)
    resolve = lambda kind, name: resolve_paper_entity(registry, aliases, kind, name)
    labels = {family: set() for family in FAMILIES}
    spans = {"located_claims": set(), "supported_claims": set(), "located_details": set(), "located_fields": set()}
    mentions = mention_keys(paper)
    for kind, name in sorted(mentions):
        labels["mentions"].add(_key("mentions", (kind, name)))
        record = resolve(kind, name)
        labels["entities"].add(_key("entities", (kind, record["name"])))
    for row in aliases:
        left, right = resolve(row["kind"], row["short"]), resolve(row["kind"], row["long"])
        if left["canonical_id"] == right["canonical_id"] and right.get("local_aliases"):
            labels["aliases"].add(_key("aliases", (row["kind"], row["short"], row["long"])))
    supported = located = 0
    for claim in bundle["claims"]:
        anchor = _span(document, claim.get("evidence"))
        if not anchor:
            continue
        located += 1
        spans["located_claims"].add(anchor)
        if not is_current_support(claim):
            continue
        supported += 1
        spans["supported_claims"].add(anchor)
        endpoints = claim_endpoints(claim, resolve)
        # Endpoint ids are authoritative; raw spellings remain in the claim.
        records = {row["canonical_id"]: row for row in registry.records()}
        for left, right, predicate in claim_relations(claim, claim["evidence"]["quote"], endpoints):
            src = records[left] if left is not None else {"type": "paper", "name": paper.source_hash}
            dst = records[right]
            labels["relations"].add(_key("relations", (
                src["type"], src["name"], predicate, dst["type"], dst["name"])))
    for row in paper.knowledge_details:
        anchor = _span(document, row.get("evidence"), located_detail=True)
        if not anchor:
            continue
        kind, field = row.get("kind"), row.get("field")
        if field not in DETAIL_FIELDS.get(kind, {}):
            continue
        name = paper.source_hash if kind == "paper" else resolve(kind, row["entity"])["name"]
        labels["details"].add(_key("details", (kind, name, field)))
        spans["located_details"].add(anchor)
    for row in paper.field_evidence:
        anchor = _span(document, row, located_detail=True)
        if anchor:
            spans["located_fields"].add(anchor)
    stats = {"mode": paper.extraction_mode, "total_claims": len(bundle["claims"]),
             "located_claims": located, "supported_claims": supported,
             "counts": {key: len(value) for key, value in labels.items()}}
    return labels, spans, stats


def gold_labels(entry, pages, parser):
    if entry.get("parser") and entry["parser"] != parser:
        raise ValueError("Gold parser identity differs from source")
    result = {}
    for family, annotation in entry.get("labels", {}).items():
        if family not in FAMILIES or type(annotation.get("complete")) is not bool:
            raise ValueError("Invalid annotation family/completeness")
        keys = set()
        for row in annotation["items"]:
            key = _key(family, row["key"])
            if not row.get("anchors"):
                raise ValueError("A gold label requires an original anchor")
            for anchor in row["anchors"]:
                check_anchor(pages, anchor)
            if key in keys:
                raise ValueError("Duplicate gold label")
            keys.add(key)
        result[family] = (keys, annotation["complete"])
    return result


def metric(predicted, expected, complete):
    tp = len(predicted & expected)
    precision = tp / len(predicted) if complete and predicted else (0.0 if complete and expected else None)
    recall = tp / len(expected) if expected else None
    f1 = (2 * precision * recall / (precision + recall) if precision + recall else 0.0
          ) if precision is not None and recall is not None else None
    return {"predicted": len(predicted), "gold": len(expected), "matched": tp,
            "complete": complete, "precision": precision, "recall": recall, "f1": f1}


def read_gold(gold):
    if gold is None:
        return {}
    if gold.get("version") != 1:
        raise ValueError("Unknown knowledge annotation format")
    result = {}
    for entry in gold["papers"]:
        sid = entry.get("source_id", "")
        if not HASH.fullmatch(sid) or sid in result:
            raise ValueError("Duplicate or invalid gold source ID")
        result[sid] = entry
    return result


def template(fixture):
    anchors = reference_anchors(fixture).get("all", [])
    return {"version": 1, "annotation": "Unreviewed empty annotation template; fill and check against originals.",
            "papers": [{"source_id": sid, "labels": {
                family: {"complete": False, "items": []} for family in FAMILIES}}
                for sid in sorted({a["source_id"] for a in anchors})]}


def _anchor_score(anchors, spans):
    hits = 0
    for a in anchors:
        key = (a["page"], a["start"], a["end"])
        for page, lo, hi in spans.get(a["source_id"], ()):
            if page == key[0] and 2 * (min(hi, key[2]) - max(lo, key[1])) >= key[2] - key[1]:
                hits += 1
                break
    return {"anchors": len(anchors), "matched": hits,
            "recall": hits / len(anchors) if anchors else None}


def evaluate(root, fixture, gold=None):
    config = load_config(root)
    registry = load_entity_registry(config.root, wiki_root=config.wiki_root)
    anchors = reference_anchors(fixture)
    annotated = read_gold(gold)
    by_source = defaultdict(list)
    for anchor in anchors.get("all", []):
        by_source[anchor["source_id"]].append(anchor)
    source_ids = sorted(set(by_source) | set(annotated))
    if not source_ids:
        raise ValueError("Empty evaluation population")
    per_paper = []
    all_spans = defaultdict(dict)
    aggregate = defaultdict(lambda: {"predicted": set(), "gold": set(), "complete": True, "papers": 0})
    for sid in source_ids:
        if not HASH.fullmatch(sid):
            raise ValueError("Invalid fixture source ID")
        files = list((config.root / "raw" / "papers").glob(sid + ".*"))
        if (len(files) != 1 or not files[0].is_file()
                or not files[0].resolve().is_relative_to((config.root / "raw" / "papers").resolve())
                or digest(files[0].read_bytes()) != sid):
            raise ValueError("Missing or changed original: " + sid)
        extraction = config.root / "data" / "extractions" / (sid + ".json")
        raw = extraction.read_bytes()
        paper = StructuredPaper.from_dict(json.loads(raw))
        if paper.source_hash != sid:
            raise ValueError("Extraction source mismatch: " + sid)
        document = parse_for_paper(files[0], paper)
        parser = document_parser_identity(document)
        pages = {p.number: p.text for p in document.pages}
        for anchor in by_source[sid]:
            check_anchor(pages, anchor)
        gold_by_family = gold_labels(annotated.get(sid, {}), pages, parser)
        # Reverify in memory; never accept cached statuses without current raw
        # support, and never write the resulting bundle back into the workspace.
        service = ClaimsService(config)
        existing = service.load(sid)
        bundle = verify_paper(paper, document, sid, existing=existing)
        labels, spans, stats = predictions(paper, document, bundle, registry)
        results = {}
        for family, (keys, complete) in gold_by_family.items():
            results[family] = metric(labels[family], keys, complete)
            acc = aggregate[family]
            acc["predicted"].update((sid, *k) for k in labels[family])
            acc["gold"].update((sid, *k) for k in keys)
            acc["complete"] &= complete
            acc["papers"] += 1
        for name, values in spans.items():
            all_spans[name][sid] = values
        claims_file = service.path(sid)
        per_paper.append({"source_id": sid, "parser": parser,
                          "extraction_sha256": digest(raw),
                          "claim_cache_sha256": digest(claims_file.read_bytes()) if claims_file.is_file() else None,
                          "labels": results, **stats})
    coverage = {split: {name: _anchor_score(rows, owners) for name, owners in all_spans.items()}
                for split, rows in anchors.items()}
    return {"papers": len(per_paper), "source_results": per_paper, "reference_anchor_coverage": coverage,
            "label_metrics": {family: {**metric(v["predicted"], v["gold"], v["complete"]), "annotated_papers": v["papers"]}
                              for family, v in aggregate.items()},
            "registry_fingerprint": registry.policy_fingerprint,
            "annotation": (gold or {}).get("annotation", "No typed gold labels; reference-span coverage only.")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, default=FIXTURE)
    parser.add_argument("--gold", type=Path, help="Optional source-anchored entity/relationship annotations")
    parser.add_argument("--run", action="append", default=[], metavar="LABEL=WORKSPACE")
    parser.add_argument("--template", action="store_true", help="Emit empty typed gold scaffold")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    fixture = read(args.fixture)
    if args.template:
        if args.run or args.gold:
            parser.error("--template cannot be combined with scoring")
        result = template(fixture)
    else:
        if not args.run:
            parser.error("Specify at least one --run LABEL=WORKSPACE")
        gold = read(args.gold) if args.gold else None
        runs, source_contract = {}, None
        for run in args.run:
            label, sep, root = run.partition("=")
            if not sep or not label or not root or label in runs:
                parser.error("Invalid or duplicate run label")
            report = evaluate(Path(root), fixture, gold)
            contract = [(row["source_id"], row["parser"]) for row in report["source_results"]]
            if source_contract is not None and contract != source_contract:
                raise ValueError("Compared runs must use identical sources and parsers")
            source_contract = contract
            runs[label] = report
        result = {"version": 1, "fixture_sha256": digest(args.fixture.read_bytes()),
                  "gold_sha256": digest(args.gold.read_bytes()) if args.gold else None,
                  "scorer_sha256": digest(Path(__file__).read_bytes()),
                  "fixture_annotation": fixture.get("annotation"), "runs": runs}
    output = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.write_text(output, encoding="utf-8")
    else:
        print(output, end="")


if __name__ == "__main__":
    main()
