"""Per-study reading sections for both basic and attributed shared Wiki pages."""
from collections import defaultdict
from urllib.parse import urlencode

from ..extraction.evidence import DETAIL_FIELDS, clean_reading_text, current_detail_span
from ..extraction.document_knowledge import resolve_paper_entity, name_key, page_entity_spellings
from ..extraction.paper_fusion import reading_key
from ..graph.roles import LABELS, claim_endpoints, claim_relations
from ..parsing.registry import document_parser_identity


def current_details(source, spec, registry=None):
    """A located reading note stays pending even when the original matches."""
    kind = spec["type"]
    # Match only known spellings on this page. Looking up a novel model-supplied
    # name via EntityRegistry.resolve() would register it as a new identity.
    names = page_entity_spellings(spec, source.source_id, getattr(source, "entity_aliases", ()), registry)
    name_keys = {name_key(name) for name in names}
    pages = {page.number: page.text for page in source.document.pages}
    identity = document_parser_identity(source.document)
    for row in source.paper.knowledge_details:
        field = row.get("field")
        if row.get("kind") != kind or not isinstance(field, str) or field not in DETAIL_FIELDS[kind]:
            continue
        if kind != "paper":
            name = row.get("entity")
            if not isinstance(name, str) or name_key(name) not in name_keys:
                continue
        span = row.get("evidence")
        if not current_detail_span(span, pages, identity):
            continue
        page, start, end = (span[k] for k in ("page", "char_start", "char_end"))
        text = clean_reading_text(row.get("text"))
        if text:
            query = urlencode({"page": page, "start": start, "end": end, **identity})
            link = f"[原文第 {page} 页](/api/documents/{source.source_id}/evidence?{query})"
            yield {**row, "text": text}, link


def grouped_details(source, spec, registry=None):
    """Fold equivalent readings on a single entity page, keeping every distinct locator."""
    groups = {}
    for row, link in current_details(source, spec, registry):
        quote = (row.get("evidence") or {}).get("quote", "")
        # A single page can receive multiple studies; the calling loop invokes
        # this separately for each source. Narrower evidence stays separate.
        key = (row["field"], reading_key(row["text"]), reading_key(quote))
        _, links = groups.setdefault(key, (row, []))
        if link not in links:
            links.append(link)
    return [(row, " · ".join(links)) for row, links in groups.values()]


def _roles(spec, registry):
    roles = defaultdict(dict)
    for i, (source, claim) in enumerate(spec["claims"], 1):
        evidence = claim["evidence"]
        parser = document_parser_identity(source.document)
        if any(evidence.get(k) and evidence[k] != v for k, v in parser.items()):
            continue
        endpoints = claim_endpoints(claim, lambda kind, name:
            resolve_paper_entity(registry, getattr(source, "entity_aliases", ()), kind, name))
        names = {}
        for key, _, name in endpoints:
            names.setdefault(key, name)
        relations = claim_relations(claim, evidence.get("quote"), endpoints)
        for subject, target, role in sorted(relations, key=lambda r: (r[0] or "", r[1], r[2])):
            if spec["id"] not in (subject, target):
                continue
            if subject is None:
                label = LABELS[role]
            elif role == "SUBTOPIC_OF":
                label = f"{names[subject]} 是 {names[target]} 的子主题"
            elif role == "VARIANT_OF":
                label = f"{names[subject]} 是 {names[target]} 的变体"
            else:
                label = f"{names[subject]} {LABELS[role]} {names[target]}"
            roles[source.source_id].setdefault(label, i)
    return roles


def render_studies(spec, registry, literal):
    kind = spec["type"]
    heading = {"method": "所属论文与应用场景", "dataset": "关联论文与用途记录", "topic": "相关论文"}[kind]
    lines = ["## " + heading, "", "以下按来源论文组织。带引用编号的已支持关系与待核验的阅读解读分别展示；原文位置匹配不等于语义审核通过。", ""]
    bindings = _roles(spec, registry)
    for src, _, role in spec["contributors"]:
        verified = bindings[src.source_id]
        labels = "、".join(f"{literal(label)} [{i}]" for label, i in verified.items())
        lines.extend(["### [[" + src.paper.title + "]] · " + (labels or "相关文献 · 关系类型待核验"), ""])
        details = []
        notes = grouped_details(src, spec, registry)
        legacy = {"method": ("role", "principle"), "dataset": ("role", "statistics"), "topic": ()}[kind]
        items = {"method": src.paper.methods, "dataset": src.paper.datasets, "topic": []}[kind]
        # Prefer richer anchored notes to older summaries for the same field.
        missing = {"role": "application" if kind == "method" else "usage",
                   "principle": "principle", "statistics": "size"}
        seen = set()
        problem = clean_reading_text(src.paper.research_problem)
        if kind != "topic" and problem:
            details.append("- 研究任务：" + literal(problem.split("\n\n")[0]))
        for row, link in notes:
            label = DETAIL_FIELDS[kind][row["field"]]
            details.append("- " + label + "：" + literal(row["text"]) + " · " + link)
            seen.add(row["field"])
        for item in items:
            if resolve_paper_entity(registry, getattr(src, "entity_aliases", ()), kind, item.name)["canonical_id"] != spec["id"]:
                continue
            for key in legacy:
                field = missing[key]
                value = clean_reading_text(getattr(item, key))
                if value and field not in seen:
                    details.append("- " + DETAIL_FIELDS[kind][field] + "：" + literal(value))
                    seen.add(field)
        role = clean_reading_text(role)
        if role and missing["role"] not in seen:
            details.append("- 文献中的用途：" + literal(role))
        if details:
            lines.extend(["**阅读解读（待核验）**", "", *details, ""])
        else:
            lines.append("")
    return [*lines, ""]
