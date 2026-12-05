"""A research-reader graph projection, separate from the audit/debug graph contract.

Four object types only. Wiki links and extraction associations are navigation,
not facts. Verified predicates need a supported, entity-bound claim; a citation
needs a source-located bibliography match. Projection never calls a model.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, Optional
from urllib.parse import urlencode

from ..index.database import Database
from .navigation import reading_view
from .lineage import read_state, stable_partition
from ..wiki.manager import parse_frontmatter
from ..wiki.entities import load_entity_registry
from ..wiki.routing import method_category_metadata
from ..qa.retrieval import _validated_span
from ..verification.claims import ClaimsService, is_current_support
from ..models import StructuredPaper
from ..extraction.document_knowledge import META_KEY, validated_document_aliases, resolve_paper_entity
from .citations import uploaded_citations
from .roles import LABELS, _dataset_role, claim_endpoints, claim_relations


def _id(path: str) -> str:
    return "research:" + hashlib.sha256(path.encode()).hexdigest()[:20]


def _manifest_pages(wiki_root: Path) -> list[Dict[str, Any]]:
    """Read optional compiler records without making navigation depend on them."""
    try:
        manifest = json.loads((wiki_root / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(manifest, dict) or not isinstance(manifest.get("pages"), list):
        return []
    return [page for page in manifest["pages"] if isinstance(page, dict)]


def _claim_relations(workspace, database, source_hash, claims, linked, registry, documents):
    """Bind approved evidence once per claim, to unique typed pages of this paper."""
    by_identity = defaultdict(set)
    for page in linked:
        try:
            identity = registry.resolve(page["type"], page["title"])["canonical_id"]
            by_identity[identity].add(int(page["id"]))
        except ValueError:
            continue
    active = {key: next(iter(ids)) for key, ids in by_identity.items() if len(ids) == 1}
    if not active or not claims:
        return
    config = SimpleNamespace(root=workspace)
    # A directly revoked review takes effect even before Wiki recompilation.
    # Historical manifests without extraction caches can be read on their own.
    try:
        bundle = ClaimsService(config).load(source_hash)
    except (ValueError, OSError):
        return
    if bundle.get("source_hash", source_hash) != source_hash:
        return
    if not bundle and (workspace / "data" / "extractions" / (source_hash + ".json")).is_file():
        return
    # Read the optional local alias record once; source identity and its exact
    # parser-owned definition are checked before using it for any edge.
    alias_paper = None
    aliases_by_parser = {}
    if re.fullmatch(r"[a-f0-9]{64}", source_hash):
        try:
            payload = json.loads((workspace / "data" / "extractions" / (source_hash + ".json")).read_text(encoding="utf-8"))
            if (isinstance(payload, dict) and payload.get("source_hash") == source_hash
                    and isinstance(payload.get("extraction_meta"), dict)
                    and META_KEY in payload["extraction_meta"]):
                alias_paper = StructuredPaper.from_dict(payload)
        except (OSError, ValueError, TypeError):
            pass
    approved = {item.get("claim_id"): item for item in bundle.get("claims", [])
                if isinstance(item.get("claim_id"), str) and item.get("source_id") == source_hash
                and is_current_support(item)}
    for claim in claims:
        if not isinstance(claim, dict) or not is_current_support(claim):
            continue
        evidence = claim.get("evidence")
        if (not isinstance(claim.get("claim_id"), str) or not claim["claim_id"].strip()
                or not isinstance(claim.get("entities"), list) or not isinstance(evidence, dict)
                or claim.get("source_id") not in (None, "", source_hash)
                or evidence.get("source_id") not in (None, "", source_hash)
                or (evidence.get("evidence_text") and evidence.get("quote") != evidence["evidence_text"])):
            continue
        if bundle:
            current = approved.get(claim["claim_id"])
            if (not current or any(current.get(k) != claim.get(k) for k in ("statement", "entities", "attributes"))
                    or any(current.get("evidence", {}).get(k) != evidence.get(k)
                           for k in ("source_id", "quote", "page_number", "char_start", "char_end", "parser_id", "parser_version"))):
                continue
        if alias_paper is None:
            endpoints = claim_endpoints(claim, registry.resolve)
            if not any(key in active for key, _, _ in endpoints):
                continue
        span = _validated_span(config, database, {**evidence, "source_id": source_hash}, documents)
        if not span:
            continue
        parser_key = str(span.get("parser_id") or "")
        document = documents[(source_hash, parser_key)][0]
        if alias_paper is not None:
            if parser_key not in aliases_by_parser:
                aliases_by_parser[parser_key] = validated_document_aliases(alias_paper, document)
            aliases = aliases_by_parser[parser_key]
            endpoints = claim_endpoints(claim, lambda kind, name:
                resolve_paper_entity(registry, aliases, kind, name))
            if not any(key in active for key, _, _ in endpoints):
                continue
        span.update(parser_id=document.parser_id, parser_version=document.parser_version)
        support = {"claim_id": claim["claim_id"], "span": span}
        for subject, target, role in claim_relations(claim, span["evidence_text"], endpoints):
            if target in active and (subject is None or subject in active):
                yield active.get(subject), active[target], role, support


def _relation_edge(source: str, target: str, relation: str, origin: str,
                   source_id: str = "", supports: Optional[list[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """An explicit trust contract; absence of evidence can never imply support.

    Evidence objects use the same stable raw-span key as original-text search.
    Multiple claims can share a quote, so each span is sent only once with its
    own claim IDs. Private absolute paths from the validator are not exposed.
    """
    evidence: Dict[str, Dict[str, Any]] = {}
    claim_ids = []
    for support in supports or []:
        claim_id, span = support.get("claim_id"), support["span"]
        span_source = span["source_id"]
        reference = (f"raw:{span_source}:{span['page_number']}:"
                     f"{span['char_start']}:{span['char_end']}")
        if claim_id and claim_id not in claim_ids:
            claim_ids.append(claim_id)
        if reference in evidence:
            if claim_id and claim_id not in evidence[reference]["claim_ids"]:
                evidence[reference]["claim_ids"].append(claim_id)
            continue
        parser_id = str(span.get("parser_id") or "")
        parser_version = str(span.get("parser_version") or "")
        query: Dict[str, Any] = {"page": span["page_number"], "start": span["char_start"],
                                 "end": span["char_end"]}
        if parser_id:
            query["parser_id"] = parser_id
        if parser_version:
            query["parser_version"] = parser_version
        evidence[reference] = {
            "evidence_ref": reference, "claim_ids": [claim_id] if claim_id else [],
            "source_id": span_source, "page_number": span["page_number"],
            "char_start": span["char_start"], "char_end": span["char_end"],
            "locator": span["locator"], "evidence_text": span["evidence_text"],
            "parser_id": parser_id, "parser_version": parser_version,
            "source_hash_verified": True,
            "filename": Path(str(span.get("original_name") or "source")).name,
            "evidence_url": f"/api/documents/{span_source}/evidence?" + urlencode(query),
            "file_url": f"/api/documents/{span_source}/file?inline=true#page={span['page_number']}",
        }
        if claim_id:
            evidence[reference]["claim_id"] = claim_id
        if support.get("basis"):
            evidence[reference]["citation_basis"] = support["basis"]
    verified = bool(evidence)
    key = (source, target, relation)
    edge = {
        "id": "edge:" + hashlib.sha256("|".join(key).encode()).hexdigest()[:18],
        "source": source, "target": target, "semantic": relation, "relation": relation,
        "label": LABELS[relation], "trust_level": "verified" if verified else "extracted",
        "verification_status": "supported" if verified else "pending_review",
        "relation_origin": "verified_claim" if claim_ids and verified else origin,
        "claim_ids": claim_ids, "evidence_refs": list(evidence),
        "evidence_items": list(evidence.values()),
    }
    if source_id:
        edge["source_id"] = source_id
    if verified:
        # Preserve the old single-evidence fields for existing API clients.
        first = edge["evidence_items"][0]
        edge.update({"locator": first["locator"],
                     "page_number": first["page_number"], "char_start": first["char_start"],
                     "char_end": first["char_end"], "evidence": first["evidence_text"]})
        if first.get("claim_id"):
            edge["claim_id"] = first["claim_id"]
        if origin == "reference_match":
            edge["citation_basis"] = "doi" if any(s.get("basis") == "doi" for s in supports) else "exact_title"
    return edge


def _topic_groups(nodes: list[Dict[str, Any]], edges: list[Dict[str, Any]]) -> list[Dict[str, Any]]:
    """Overlapping reading groups based on real Topic associations, not a taxonomy.

    A paper can belong to several groups. Group membership is navigation only:
    it does not turn any underlying extracted relation into an approved fact.
    """
    by_id = {node["id"]: node for node in nodes}
    adjacency: Dict[str, set[str]] = defaultdict(set)
    for edge in edges:
        adjacency[edge["source"]].add(edge["target"])
        adjacency[edge["target"]].add(edge["source"])
    groups = []
    for topic in sorted((node for node in nodes if node["type"] == "TOPIC"),
                        key=lambda node: (node["name"].casefold(), node["id"])):
        papers = {node_id for node_id in adjacency[topic["id"]]
                  if by_id.get(node_id, {}).get("type") == "PAPER"}
        members = {topic["id"], *papers}
        for paper in papers:
            members.update(node_id for node_id in adjacency[paper]
                           if by_id.get(node_id, {}).get("type") in {"METHOD", "DATASET"})
        groups.append({"id": topic["id"], "topic_id": topic["id"], "name": topic["name"],
                       "node_ids": sorted(members), "paper_ids": sorted(papers),
                       "node_count": len(members), "paper_count": len(papers),
                       "basis": "existing_topic_associations", "verification_status": "navigation_only"})
    return groups


def project_research_graph(
    database: Database, workspace: Path, center: Optional[str] = None,
    depth: int = 1, limit: int = 120, wiki_root: Optional[Path] = None,
    *, community: str = "", topic: str = "", paper_ids: tuple[str, ...] = (),
    year_min: Optional[int] = None, year_max: Optional[int] = None,
    compare: bool = False, include_derived: bool = False, timeline_offset: Optional[int] = None,
    community_match_threshold: float = 0.6, lineage_conn=None, overview=False, method_category: str = "",
) -> Dict[str, Any]:
    wiki_root = Path(wiki_root) if wiki_root is not None else workspace / "wiki"
    entity_registry = load_entity_registry(workspace, wiki_root=wiki_root)
    lineage_token = read_state(lineage_conn) if lineage_conn is not None else None
    pages = database.list_wiki_pages(limit=-1)
    page_by_pk = {int(page["id"]): page for page in pages}
    node_ids = {}
    for page in pages:
        path = Path(page["path"])
        try:
            portable = path.resolve().relative_to(workspace.resolve()).as_posix()
        except ValueError:
            portable = "/".join(path.parts[-3:])
        node_ids[int(page["id"])] = _id(portable)
    nodes = []
    metadata = {}
    for page in pages:
        pk = int(page["id"])
        detail = database.get_wiki_page(pk) or {}
        front = parse_frontmatter(detail.get("content") or "")
        metadata[pk] = front
        aliases = front.get("aliases") or []
        if isinstance(aliases, str):
            aliases = [aliases]
        if not isinstance(aliases, list):
            aliases = []
        nodes.append({
            "id": node_ids[pk],
            "name": str(front.get("display_title") or page["title"]),
            "original_name": str(page["title"]),
            "type": str(page.get("type") or "").upper(),
            "page_id": pk,
            "aliases": list(dict.fromkeys(value.strip() for value in aliases if isinstance(value, str) and value.strip())),
        })
        if page.get("type") == "paper":
            year = str(front.get("year") or "")
            nodes[-1]["year"] = int(year) if re.fullmatch(r"[1-9][0-9]{3}", year) else None
        elif page.get("type") == "method":
            active_sources = {row["source_id"] for row in detail.get("sources", [])}
            rows = front.get("method_category_sources")
            nodes[-1].update(method_category_metadata(
                row for row in (rows if isinstance(rows, list) else [])
                if isinstance(row, dict) and isinstance(row.get("source_id"), str) and row["source_id"] in active_sources
            ))
    raw_edges = database.conn.execute(
        "SELECT source_id,target_id,relation FROM links ORDER BY source_id,target_id"
    ).fetchall()
    edges = []
    manifest_pages = _manifest_pages(wiki_root)
    claims_by_source = {}
    for page in manifest_pages:
        if (page.get("type") != "paper" or not isinstance(page.get("sources"), list)
                or not isinstance(page.get("claims"), list)):
            continue
        for source_id in page["sources"]:
            if isinstance(source_id, str) and source_id:
                claims_by_source[source_id] = page["claims"]
    validated_documents: Dict[Any, Any] = {}
    linked_by_paper = defaultdict(set)
    for link in raw_edges:
        sid, tid = int(link["source_id"]), int(link["target_id"])
        if (page_by_pk.get(sid, {}).get("type") == "paper"
                and page_by_pk.get(tid, {}).get("type") in ("method", "topic", "dataset")):
            linked_by_paper[sid].add(tid)
    paper_by_source = {
        str(metadata[pk].get("source_hash")): pk
        for pk, page in page_by_pk.items()
        if page["type"] == "paper" and metadata[pk].get("source_hash")
    }
    active_by_path = {Path(page["path"]).resolve(): pk for pk, page in page_by_pk.items()}
    manifest_targets = defaultdict(set)
    for item in manifest_pages:
        if (not isinstance(item.get("type"), str) or item["type"] not in {"method", "dataset", "topic"}
                or not isinstance(item.get("path"), str) or not item["path"].strip()):
            continue
        try:
            tid = active_by_path.get((workspace / item["path"]).resolve())
        except (OSError, ValueError, RuntimeError):
            continue
        if tid is None or page_by_pk[tid]["type"] != item["type"]:
            continue
        sources = item.get("sources") or []
        if not isinstance(sources, list):
            continue
        for source_id in sources:
            if not isinstance(source_id, str) or not source_id:
                continue
            sid = paper_by_source.get(source_id)
            if sid is None:
                continue
            manifest_targets[sid].add(tid)
    entity_facts = defaultdict(list)
    for sid in sorted(linked_by_paper.keys() | manifest_targets.keys()):
        targets = linked_by_paper[sid] | manifest_targets[sid]
        source_hash = str(metadata[sid].get("source_hash") or "")
        paper_facts = defaultdict(lambda: defaultdict(list))
        for source, target, role, support in _claim_relations(
                workspace, database, source_hash, claims_by_source.get(source_hash, []),
                [page_by_pk[pk] for pk in sorted(targets)], entity_registry, validated_documents):
            if source is None:
                paper_facts[target][role].append(support)
            else:
                entity_facts[source, target, role].append(support)
        for tid in sorted(targets):
            fallback = {"topic": "STUDIES_TOPIC", "method": "REFERENCES_METHOD",
                        "dataset": "MENTIONS_DATASET"}[page_by_pk[tid]["type"]]
            origin = "wiki_link" if tid in linked_by_paper[sid] else "compiler_manifest"
            if origin == "compiler_manifest":
                fallback = "EXTRACTED_ASSOCIATION"
            for role in sorted(paper_facts[tid]) or [fallback]:
                edges.append(_relation_edge(node_ids[sid], node_ids[tid], role, origin,
                                            source_hash, paper_facts[tid].get(role)))
    for (sid, tid, role), supports in sorted(entity_facts.items()):
        sources = {s["span"]["source_id"] for s in supports}
        edges.append(_relation_edge(node_ids[sid], node_ids[tid], role, "verified_claim",
                                    sources.pop() if len(sources) == 1 else "", supports))
    for sid, tid, source_hash, supports in uploaded_citations(
            workspace, database, paper_by_source, page_by_pk, metadata, validated_documents):
        edges.append(_relation_edge(node_ids[sid], node_ids[tid], "CITES_PAPER", "reference_match",
                                    source_hash, supports))
    result = reading_view(nodes, edges, _topic_groups(nodes, edges), center=center, depth=depth,
                          limit=limit, community=community, topic=topic, paper_ids=paper_ids,
                          year_min=year_min, year_max=year_max, compare=compare,
                          include_derived=include_derived, timeline_offset=timeline_offset, overview=overview,
                          method_category=method_category,
                          papers_by_source={s: node_ids[pk] for s, pk in paper_by_source.items()},
                          resolve_groups=(lambda groups: stable_partition(
                              lineage_conn, lineage_token, groups, community_match_threshold))
                          if lineage_conn is not None else None)
    result.update(relation_labels={**LABELS, "SHARES_KNOWLEDGE": "共享研究知识"}, mode="research")
    return result
