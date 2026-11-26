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
from ..qa.retrieval import _validated_span
from ..verification.claims import is_current_support
from .citations import uploaded_citations
from .roles import _term, entity_relation, paper_roles

LABELS = {
    "STUDIES_TOPIC": "研究主题",
    "REFERENCES_METHOD": "关联方法",
    "PROPOSES_METHOD": "提出方法",
    "USES_METHOD": "采用方法",
    "COMPARES_METHOD": "比较方法",
    "IMPROVES_METHOD": "改进方法",
    "VARIANT_OF": "方法变体",
    "SUBTOPIC_OF": "是其子主题",
    "CITES_PAPER": "引用论文",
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
    term = _term(name)
    # PDF soft line wraps do not end the scope of a negation or future plan.
    text = re.sub(r"(?<!\n)\n(?!\n)", " ", quote.replace("\r\n", "\n").replace("’", "'"))
    # Keep conjunctions such as "not train on A and test on B" together: the
    # negation may govern both. Explicit contrast starts a separate clause.
    text = re.sub(r"\bet al\.(?=\s)", "et al", text, flags=re.I)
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
        attributed = re.search(r"\b(?:earlier|prior|previous|other) (?:work|studies|research)|"
                               r"\b(?:according to|et al|cited work)\b|先前研究|此前研究|已有研究|据报道", clause, re.I)
        if attributed or re.search(non_assertive, clause, re.I):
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


def _claim_relations(workspace, database, source_hash, claims, linked, registry, documents):
    """Bind approved evidence once per claim, to unique typed pages of this paper."""
    by_identity = defaultdict(set)
    for page in linked:
        try:
            identity = registry.resolve(page["type"], page["title"])["canonical_id"]
            by_identity[identity].add(int(page["id"]))
        except ValueError:
            continue
    for claim in claims:
        if not isinstance(claim, dict):
            continue
        evidence = claim.get("evidence")
        if (not is_current_support(claim)
                or not isinstance(claim.get("claim_id"), str) or not claim["claim_id"].strip()
                or not isinstance(claim.get("entities"), list) or not isinstance(evidence, dict)
                or claim.get("source_id") not in (None, "", source_hash)
                or evidence.get("source_id") not in (None, "", source_hash)):
            continue
        bound = []
        for entry in claim["entities"]:
            if not isinstance(entry, dict) or entry.get("type") not in ("topic", "method", "dataset"):
                continue
            name, kind = entry.get("name"), entry["type"]
            if not isinstance(name, str) or not name.strip():
                continue
            try:
                ids = by_identity.get(registry.resolve(kind, name)["canonical_id"], set())
            except ValueError:
                continue
            if len(ids) == 1:
                bound.append((next(iter(ids)), kind, name.strip()))
        if not bound:
            continue
        span = _validated_span(SimpleNamespace(root=workspace), database,
                               {**evidence, "source_id": source_hash}, documents)
        if not span:
            continue
        document = documents[(source_hash, str(span.get("parser_id") or ""))][0]
        span.update(parser_id=document.parser_id, parser_version=document.parser_version)
        support = {"claim_id": claim["claim_id"], "span": span}
        # A longer quote may also describe another paper's work. New predicates
        # must occur within the reviewed statement itself when it is available.
        text = span["evidence_text"]
        statement = claim.get("statement")
        if isinstance(statement, str) and statement.strip():
            compact = " ".join(statement.split())
            text = compact if compact in " ".join(text.split()) else ""
        for pk, kind, name in bound:
            if kind == "dataset":
                role = _dataset_role(text, name)
                if role:
                    yield None, pk, role, support
                continue
            others = [other for other_pk, other_kind, other in bound if other_pk != pk and other_kind == "method"]
            for role in sorted(paper_roles(text, kind, name, others)):
                yield None, pk, role, support
            for other_pk, other_kind, other_name in bound:
                if pk != other_pk and kind == other_kind:
                    role = entity_relation(text, kind, name, other_name)
                    if role:
                        yield pk, other_pk, role, support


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
    community_match_threshold: float = 0.6, lineage_conn=None,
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
    entity_facts = defaultdict(list)
    for sid, targets in linked_by_paper.items():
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
            for role in sorted(paper_facts[tid]) or [fallback]:
                edges.append(_relation_edge(node_ids[sid], node_ids[tid], role, "wiki_link",
                                            source_hash, paper_facts[tid].get(role)))
    for (sid, tid, role), supports in sorted(entity_facts.items()):
        sources = {s["span"]["source_id"] for s in supports}
        edges.append(_relation_edge(node_ids[sid], node_ids[tid], role, "verified_claim",
                                    sources.pop() if len(sources) == 1 else "", supports))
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
    for sid, tid, source_hash, supports in uploaded_citations(
            workspace, database, paper_by_source, page_by_pk, metadata, validated_documents):
        edges.append(_relation_edge(node_ids[sid], node_ids[tid], "CITES_PAPER", "reference_match",
                                    source_hash, supports))
    result = reading_view(nodes, edges, _topic_groups(nodes, edges), center=center, depth=depth,
                          limit=limit, community=community, topic=topic, paper_ids=paper_ids,
                          year_min=year_min, year_max=year_max, compare=compare,
                          include_derived=include_derived, timeline_offset=timeline_offset,
                          papers_by_source={s: node_ids[pk] for s, pk in paper_by_source.items()},
                          resolve_groups=(lambda groups: stable_partition(
                              lineage_conn, lineage_token, groups, community_match_threshold))
                          if lineage_conn is not None else None)
    result.update(relation_labels={**LABELS, "SHARES_KNOWLEDGE": "共享研究知识"}, mode="research")
    return result
