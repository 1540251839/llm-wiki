"""A research-reader graph projection, separate from the audit/debug graph contract.

Four object types only. Wiki links and extraction associations are navigation,
not facts. Only source-validated, entity-bound experimental claims create a
verified relation. Projection never writes data or calls a model.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlencode

from ..index.database import Database
from ..wiki.manager import parse_frontmatter
from ..wiki.entities import load_entity_registry
from ..qa.retrieval import _validated_span
from types import SimpleNamespace

LABELS = {
    "STUDIES_TOPIC": "研究主题",
    "REFERENCES_METHOD": "关联方法",
    "MENTIONS_DATASET": "提及数据集",
    "TESTED_ON": "已核验测试用途",
    "TRAINED_ON": "已核验训练用途",
    "VALIDATED_ON": "已核验验证用途",
    "RELATED": "相关研究",
    "EXTRACTED_ASSOCIATION": "抽取关联（待核验）",
}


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


def _dataset_role(quote: str, name: str) -> str:
    """Project only affirmative, non-modal uses in the target's own clause.

    A supported quotation can faithfully report a negation or a future plan.
    Such text proves a mention, not a completed experimental use. These guards
    are deliberately conservative lexical filters, not semantic entailment.
    """
    term = re.escape(name)
    # PDF soft line wraps do not end the scope of a negation or future plan.
    text = re.sub(r"(?<!\n)\n(?!\n)", " ", quote.replace("\r\n", "\n").replace("’", "'"))
    # Keep conjunctions such as "not train on A and test on B" together: the
    # negation may govern both. Explicit contrast starts a separate clause.
    clauses = re.split(r"[.;。；\n]|\b(?:but|however|whereas|instead)\b|(?:但是|然而|而是|不过|，但|，而)",
                       text, flags=re.I)
    non_assertive = (
        r"\b(?:no|not|never|neither|nor|without|cannot|can't|couldn't|didn't|doesn't|don't|"
        r"isn't|wasn't|weren't|aren't|hasn't|haven't|hadn't|won't|wouldn't|shouldn't|"
        r"will|would|could|might|may|should|must|can|if|unless|whether|assuming|hypothetical|future)\b"
        r"|\b(?:plan(?:s|ned|ning)?|intend(?:s|ed|ing)?|aim(?:s|ed|ing)?|propos(?:e|es|ed|ing)|"
        r"expect(?:s|ed|ing)?|hop(?:e|es|ed|ing))\s+(?:to|on)\b"
        r"|\b(?:fail(?:s|ed|ing)?|attempt(?:s|ed|ing)?)\s+to\b|\bunable\s+to\b"
        r"|\b(?:planned|proposed|potential|prospective)\s+(?:experiments?|evaluations?|tests?|training|validation)\b"
        r"|(?:尚未|并未|从未|未曾|未能|没有|不曾|不再|不会|不能|无法|无需|无须|避免|拒绝)"
        r"|(?:不|未)(?:使用|采用|进行|在|训练|测试|评测|评估|验证|用于|用作)"
        r"|(?:计划|打算|准备|未来|后续|有待|预期|希望|假如|如果|假设|可能|可以|能够|建议|将要)"
        r"|(?:拟|将|若|应)(?:在|使用|采用|进行|对|用于)"
        r"|[?？]"
    )
    for clause in clauses:
        if re.search(non_assertive, clause, re.I):
            continue
        for relation, verb in (("TRAINED_ON", r"train(?:ed|ing|s)?"),
                               ("TESTED_ON", r"(?:test(?:ed|ing|s)?|evaluat(?:e|ed|es|ion))"),
                               ("VALIDATED_ON", r"validat(?:e|ed|es|ion)")):
            patterns = (
                r"\b" + verb + r"\b[^.;\n]{0,55}?\b(?:on|using|with)\s+(?:the\s+)?" + term + r"(?!\w)",
                r"(?<!\w)" + term + r"\s+(?:is|was|were|are)\s+used\s+(?:for|in)\s+" + verb + r"\b",
                r"\b(?:uses?|used)\s+(?:the\s+)?" + term + r"\s+(?:for|in)\s+" + verb + r"\b",
            )
            for pattern in patterns:
                for match in re.finditer(pattern, clause, re.I):
                    # Do not bind another explicit role's target to this one.
                    if not re.search(r"\band\s+(?:train|test|evaluat|validat)", match.group(), re.I):
                        return relation
        for relation, verb in (("TRAINED_ON", "训练"), ("TESTED_ON", "测试|评测|评估"), ("VALIDATED_ON", "验证")):
            if re.search(r"(?:在|使用|采用)\s*" + term + r"[^，。；\n]{0,12}(?:" + verb + ")", clause):
                return relation
            if re.search(term + r"\s*(?:数据集)?\s*(?:用于|用作)(?:" + verb + ")", clause):
                return relation
    return ""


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
        claim_id, span = support["claim_id"], support["span"]
        reference = (f"raw:{source_id}:{span['page_number']}:"
                     f"{span['char_start']}:{span['char_end']}")
        if claim_id not in claim_ids:
            claim_ids.append(claim_id)
        if reference in evidence:
            if claim_id not in evidence[reference]["claim_ids"]:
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
            "evidence_ref": reference, "claim_id": claim_id, "claim_ids": [claim_id],
            "source_id": source_id, "page_number": span["page_number"],
            "char_start": span["char_start"], "char_end": span["char_end"],
            "locator": span["locator"], "evidence_text": span["evidence_text"],
            "parser_id": parser_id, "parser_version": parser_version,
            "source_hash_verified": True,
            "filename": Path(str(span.get("original_name") or "source")).name,
            "evidence_url": f"/api/documents/{source_id}/evidence?" + urlencode(query),
            "file_url": f"/api/documents/{source_id}/file?inline=true#page={span['page_number']}",
        }
    verified = bool(evidence)
    key = (source, target, relation)
    edge = {
        "id": "edge:" + hashlib.sha256("|".join(key).encode()).hexdigest()[:18],
        "source": source, "target": target, "semantic": relation, "relation": relation,
        "label": LABELS[relation], "trust_level": "verified" if verified else "extracted",
        "verification_status": "supported" if verified else "pending_review",
        "relation_origin": "verified_claim" if verified else origin,
        "claim_ids": claim_ids, "evidence_refs": list(evidence),
        "evidence_items": list(evidence.values()),
    }
    if source_id:
        edge["source_id"] = source_id
    if verified:
        # Preserve the old single-evidence fields for existing API clients.
        first = edge["evidence_items"][0]
        edge.update({"claim_id": first["claim_id"], "locator": first["locator"],
                     "page_number": first["page_number"], "char_start": first["char_start"],
                     "char_end": first["char_end"], "evidence": first["evidence_text"]})
    return edge


def _topic_groups(nodes: list[Dict[str, Any]], edges: list[Dict[str, Any]],
                  visible: set[str]) -> list[Dict[str, Any]]:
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
        visible_members = members & visible
        groups.append({"id": topic["id"], "topic_id": topic["id"], "name": topic["name"],
                       "node_ids": sorted(members), "paper_ids": sorted(papers),
                       "node_count": len(members), "paper_count": len(papers),
                       "visible_node_ids": sorted(visible_members),
                       "visible_node_count": len(visible_members),
                       "basis": "existing_topic_associations", "verification_status": "navigation_only"})
    return groups


def project_research_graph(
    database: Database, workspace: Path, center: Optional[str] = None,
    depth: int = 1, limit: int = 120, wiki_root: Optional[Path] = None,
) -> Dict[str, Any]:
    wiki_root = Path(wiki_root) if wiki_root is not None else workspace / "wiki"
    entity_registry = load_entity_registry(workspace, wiki_root=wiki_root)
    pages = database.list_wiki_pages(limit=10000)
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
    degree = Counter()
    raw_edges = database.conn.execute(
        "SELECT source_id,target_id,relation FROM links ORDER BY source_id,target_id"
    ).fetchall()
    edges = []
    seen = set()
    manifest_pages = _manifest_pages(wiki_root)
    claims_by_source = {}
    for page in manifest_pages:
        if (page.get("type") != "paper" or not isinstance(page.get("sources"), list)
                or not isinstance(page.get("claims"), list)):
            continue
        for source_id in page["sources"]:
            if isinstance(source_id, str) and source_id:
                claims_by_source[source_id] = page["claims"]
    validated_documents: Dict[str, Any] = {}
    for link in raw_edges:
        sid, tid = int(link["source_id"]), int(link["target_id"])
        if sid not in node_ids or tid not in node_ids or sid == tid:
            continue
        source = page_by_pk[sid]
        target = page_by_pk[tid]
        if source["type"] != "paper" or target["type"] not in {"topic", "method", "dataset"}:
            continue
        relation = {"topic": "STUDIES_TOPIC", "method": "REFERENCES_METHOD",
                    "dataset": "MENTIONS_DATASET"}[target["type"]]
        source_hash = str(metadata[sid].get("source_hash") or "")
        supports_by_role: Dict[str, list[Dict[str, Any]]] = defaultdict(list)
        if target["type"] == "dataset":
            for claim in claims_by_source.get(source_hash, []):
                if (not isinstance(claim, dict) or not isinstance(claim.get("verification"), dict)
                        or claim["verification"].get("status") != "supported"
                        or not isinstance(claim.get("claim_id"), str) or not claim["claim_id"].strip()
                        or not isinstance(claim.get("entities"), list)
                        or not isinstance(claim.get("evidence"), dict)):
                    continue
                if (claim.get("source_id") not in (None, "", source_hash)
                        or claim["evidence"].get("source_id") not in (None, "", source_hash)):
                    continue
                try:
                    target_identity = entity_registry.resolve("dataset", target["title"])["canonical_id"]
                    entities = [entry for entry in claim["entities"] if isinstance(entry, dict)
                                and entry.get("type") == "dataset" and isinstance(entry.get("name"), str)
                                and entry["name"].strip()
                                and entity_registry.resolve("dataset", entry["name"])["canonical_id"] == target_identity]
                except ValueError:
                    # Ambiguous/untrusted aliases cannot authorize a fact edge.
                    continue
                if not entities:
                    continue
                span = _validated_span(SimpleNamespace(root=workspace), database,
                        {**(claim.get("evidence") or {}), "source_id": source_hash}, validated_documents)
                if not span:
                    continue
                # Identity aliases do not prove an experiment. Bind the role to
                # the claim's actual source spelling in the exact verified span.
                role = next((found for entry in entities
                             if (found := _dataset_role(span["evidence_text"], str(entry["name"])))), "")
                if role:
                    parsed = validated_documents.get((source_hash, str(span.get("parser_id") or "")))
                    document = parsed[0] if parsed else None
                    span = {**span,
                            "parser_id": span.get("parser_id") or getattr(document, "parser_id", ""),
                            "parser_version": span.get("parser_version") or getattr(document, "parser_version", "")}
                    supports_by_role[role].append({"claim_id": claim["claim_id"], "span": span})
        # Distinct verified roles are distinct facts. Repeated claims/spans for
        # the same role are aggregated rather than rendered as parallel edges.
        for semantic in sorted(supports_by_role) if supports_by_role else [relation]:
            edge_id = (node_ids[sid], node_ids[tid], semantic)
            if edge_id in seen:
                continue
            seen.add(edge_id)
            edges.append(_relation_edge(node_ids[sid], node_ids[tid], semantic, "wiki_link",
                                        source_hash, supports_by_role.get(semantic)))
            degree[node_ids[sid]] += 1
            degree[node_ids[tid]] += 1
    # Navigation-only fallback from the existing active compiler manifest.
    # No cache/schema writes, Claim promotion, or model calls. Stronger existing
    # links always win, and entities remain bound to their own source papers.
    paper_by_source = {
        str(metadata[pk].get("source_hash")): pk
        for pk, page in page_by_pk.items()
        if page["type"] == "paper" and metadata[pk].get("source_hash")
    }
    active_by_path = {Path(page["path"]).resolve(): pk for pk, page in page_by_pk.items()}
    connected_pairs = {(edge["source"], edge["target"]) for edge in edges}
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
            pair = (node_ids[sid], node_ids[tid])
            if pair in connected_pairs:
                continue
            relation = "EXTRACTED_ASSOCIATION"
            edges.append(_relation_edge(pair[0], pair[1], relation, "compiler_manifest", str(source_id)))
            connected_pairs.add(pair)
            degree[pair[0]] += 1
            degree[pair[1]] += 1
    by_node = {item["id"]: item for item in nodes}
    all_edges = edges
    all_nodes = nodes
    global_view = center == "__all__"
    if not global_view and (not center or center not in by_node):
        paper_nodes = [node for node in nodes if node["type"] == "PAPER"]
        anchor = max(paper_nodes or nodes, key=lambda n: degree[n["id"]], default=None)
        center = anchor["id"] if anchor else ""
    if center and not global_view:
        allowed = {center}
        frontier = {center}
        depth = max(1, min(2, int(depth)))
        adjacency: Dict[str, set[str]] = defaultdict(set)
        for edge in all_edges:
            adjacency[edge["source"]].add(edge["target"])
            adjacency[edge["target"]].add(edge["source"])
        for _ in range(depth):
            candidates = set()
            for current in frontier:
                candidates.update(adjacency[current])
            frontier = candidates - allowed
            allowed.update(frontier)
        ordered = sorted((by_node[nid] for nid in allowed if nid in by_node),
                         key=lambda n: (n["id"] != center, n["type"], n["name"]))
        selected = {node["id"] for node in ordered[:max(1, min(500, limit))]}
        nodes = [node for node in ordered if node["id"] in selected]
        edges = [edge for edge in all_edges
                 if edge["source"] in selected and edge["target"] in selected]
    if global_view:
        nodes = all_nodes[:max(1, min(500, limit))]
        selected = {node["id"] for node in nodes}
        edges = [edge for edge in all_edges if edge["source"] in selected and edge["target"] in selected]
    return {
        "nodes": nodes, "edges": edges,
        "stats": {"nodes": len(all_nodes), "edges": len(all_edges)},
        "center": center,
        "all_nodes": len(all_nodes), "all_edges": len(all_edges),
        "visible_nodes": len(nodes),
        "node_types": dict(Counter(node["type"] for node in nodes)),
        "trust_counts": dict(Counter(edge["trust_level"] for edge in edges)),
        "all_trust_counts": dict(Counter(edge["trust_level"] for edge in all_edges)),
        "topic_groups": _topic_groups(all_nodes, all_edges, {node["id"] for node in nodes}),
        "topic_grouping": "overlapping_navigation_not_taxonomy",
        "relation_labels": LABELS,
        "mode": "research",
    }
