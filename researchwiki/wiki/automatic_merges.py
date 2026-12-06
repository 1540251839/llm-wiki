"""Corpus-wide, typed identity projection used before Wiki page selection."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import sqlite3

from . import refine, synthesis
from .auto_identity import auto_identity_blocks, auto_identity_reason
from .entities import DEFAULT_ALIASES, ENTITY_TYPES, entity_id
from .entity_identity_proof import IdentityProofIndex, might_define


def _observations(sources, registry, verified_claims):
    records = {}
    for source in sources:
        if source.paper.extraction_mode == "basic" and not source.has_catalog_headings:
            continue
        mentions = [(kind, item if isinstance(item, str) else item.name)
                    for kind, items in (("method", source.paper.methods), ("dataset", source.paper.datasets),
                                        ("topic", source.paper.topics)) for item in items]
        mentions.extend((e.get("type"), e.get("name"))
                        for claim in verified_claims(source) for e in claim.get("entities") or []
                        if isinstance(e, dict))
        for kind, name in mentions:
            if kind not in ENTITY_TYPES or not name or not str(name).strip():
                continue
            record = source.resolve_entity(registry, kind, name)
            entry = records.setdefault(record["canonical_id"], {
                **{k: record[k] for k in ("canonical_id", "type", "name", "aliases", "name_zh") if k in record},
                "sources": set(),
            })
            entry["sources"].add(source.source_id)
    for row in records.values():
        row["sources"] = sorted(row["sources"])
    return records


def _page_ids(config, database):
    if database is not None:
        rows = database.conn.execute("SELECT path,id FROM wiki_pages")
        return {Path(path).resolve(): page_id for path, page_id in rows}
    if not config.db_path.is_file():
        return {}
    connection = sqlite3.connect(config.db_path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        return {Path(path).resolve(): page_id for path, page_id in connection.execute("SELECT path,id FROM wiki_pages")}
    finally:
        connection.close()


def project_automatic_merges(config, database, registry, sources, previous, verified_claims):
    """Require direct agreement for every pair in a group, including manual vetoes."""
    records = _observations(sources, registry, verified_claims)
    proof = IdentityProofIndex.from_sources(sources, list(records.values()))
    blocks = defaultdict(list)
    matches = {}
    for key, item in sorted(records.items()):
        kind = item["type"]
        keys = [(kind, value) for value in auto_identity_blocks(item["name"])]
        neighbors = {prior for block in keys for prior in blocks[block]}
        for prior in sorted(neighbors):
            left, right = records[prior], item
            reason = auto_identity_reason(kind, left["name"], right["name"])
            evidence = []
            if not reason and might_define(left, right):
                result = proof.compare(left, right)
                if result["status"] == "verified" and not result["unresolved_sources"]:
                    reason = auto_identity_reason(kind, left["name"], right["name"], explicit_alias=True)
                    evidence = result["evidence"]
            if reason and registry.permits_auto_pair(prior, key):
                matches[prior, key] = {"reason": reason, **({"evidence": evidence} if evidence else {})}
        for block in keys:
            blocks[block].append(key)
    if not matches:
        return [], []

    pages = {page["id"]: page for page in previous.get("pages", []) if isinstance(page, dict) and page.get("id")}
    old = {row["from_id"]: row for row in previous.get("auto_merges", [])}
    protected = {registry.resolve_id(r["to_id"]) for r in registry.redirects}
    protected.update(entity_id(r["type"], r["name"]) for r in DEFAULT_ALIASES)
    participants = {key for pair in matches for key in pair}
    protected.update(key for key in participants if synthesis.record_path(config.root, key).exists()
                     or refine.has_snapshot(config, key))
    old_page_ids = _page_ids(config, database)

    def preference(key):
        name = records[key]["name"]
        return (key not in protected, key not in pages, -len(records[key]["sources"]),
                "(" in name or "（" in name, name.isupper(), name.casefold(), key)

    # Select stable survivors first. A-B and B-C alone cannot join all three.
    rows, inputs = [], []
    assigned = set()
    ordered = sorted(participants, key=preference)
    for target in ordered:
        if target in assigned:
            continue
        members = [target]
        for other in ordered:
            pair = tuple(sorted((target, other)))
            if (other == target or other in assigned or other in protected or pair not in matches
                    or any(tuple(sorted((member, other))) not in matches for member in members)):
                continue
            row = {"type": records[target]["type"], "from_id": other, "to_id": target,
                   "from_name": records[other]["name"], "to_name": records[target]["name"], **matches[pair]}
            prior = old.get(other, {})
            path = pages.get(other, {}).get("path") or prior.get("from_path")
            if path:
                row["from_path"] = path
                page_id = old_page_ids.get((config.root / path).resolve()) or prior.get("from_page_id")
                if page_id:
                    row["from_page_id"] = page_id
            if registry.apply_auto_redirect(row):
                members.append(other)
                assigned.add(other)
                rows.append(row)
        if len(members) > 1:
            assigned.add(target)
            inputs.extend({k: v for k, v in records[member].items() if k != "sources"} for member in members)
    return rows, inputs
