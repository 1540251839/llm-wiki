"""Per-study reading sections for both basic and attributed shared Wiki pages."""
from collections import defaultdict
from urllib.parse import urlencode

from ..extraction.evidence import DETAIL_FIELDS
from ..extraction.document_knowledge import resolve_paper_entity, name_key
from ..graph.roles import LABELS, claim_endpoints, claim_relations
from ..parsing.registry import document_parser_identity


def current_details(source, spec, registry=None):
    """A located reading note stays pending even when the original matches."""
    kind = spec["type"]
    # Match only known spellings on this page. Looking up a novel model-supplied
    # name via EntityRegistry.resolve() would register it as a new identity.
    names = {spec["title"], *spec.get("aliases", [])}
    # The paper's validated spellings are scoped to this contributor, never
    # added to the globally published alias set.
    if registry is not None and kind != "paper":
        for alias in getattr(source, "entity_aliases", ()):
            if alias["kind"] != kind:
                continue
            target = resolve_paper_entity(registry, source.entity_aliases, kind, alias["long"])
            if target["canonical_id"] == spec["id"]:
                names.update(target.get("local_aliases", ()))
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
        if not isinstance(span, dict) or span.get("status") != "quote_matched":
            continue
        page, start, end = (span.get(k) for k in ("page", "char_start", "char_end"))
        if any(type(x) != int for x in (page, start, end)) or page not in pages:
            continue
        if (not 0 <= start < end <= len(pages[page]) or pages[page][start:end] != span.get("quote")
                or any(span.get(k) != v for k, v in identity.items())):
            continue
        if isinstance(row.get("text"), str) and row["text"].strip():
            query = urlencode({"page": page, "start": start, "end": end, **identity})
            link = f"[原文第 {page} 页](/api/documents/{source.source_id}/evidence?{query})"
            yield row, link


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
    lines = ["## " + heading, ""]
    bindings = _roles(spec, registry)
    for src, _, role in spec["contributors"]:
        verified = bindings[src.source_id]
        labels = "、".join(f"{literal(label)} [{i}]" for label, i in verified.items())
        lines.append("- [[" + src.paper.title + "]] · " + (labels or "关联记录（具体关系待核验）"))
        notes = list(current_details(src, spec, registry))
        legacy = {"method": ("role", "principle"), "dataset": ("role", "statistics"), "topic": ()}[kind]
        items = {"method": src.paper.methods, "dataset": src.paper.datasets, "topic": []}[kind]
        # Prefer richer anchored notes to older summaries for the same field.
        missing = {"role": "application" if kind == "method" else "usage",
                   "principle": "principle", "statistics": "size"}
        seen = set()
        if kind != "topic" and src.paper.research_problem.strip():
            lines.append("  - 论文任务（待核验）：" + literal(src.paper.research_problem.split("\n\n")[0]))
        for row, link in notes:
            label = DETAIL_FIELDS[kind][row["field"]]
            lines.append("  - " + label + "（待核验）：" + literal(row["text"]) + " · " + link)
            seen.add(row["field"])
        for item in items:
            if resolve_paper_entity(registry, getattr(src, "entity_aliases", ()), kind, item.name)["canonical_id"] != spec["id"]:
                continue
            for key in legacy:
                field = missing[key]
                value = getattr(item, key).strip()
                if value and field not in seen:
                    lines.append("  - " + DETAIL_FIELDS[kind][field] + "（待核验）：" + literal(value))
                    seen.add(field)
        if role and missing["role"] not in seen:
            lines.append("  - 论文用途（待核验）：" + literal(role))
    return [*lines, ""]
