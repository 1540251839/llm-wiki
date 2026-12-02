"""Per-study reading sections for both basic and attributed shared Wiki pages."""
from collections import defaultdict
from urllib.parse import urlencode

from ..extraction.evidence import DETAIL_FIELDS
from ..graph.roles import entity_relation, paper_roles
from ..parsing.registry import document_parser_identity


def current_details(source, spec):
    """A located reading note stays pending even when the original matches."""
    kind = spec["type"]
    # Match only known spellings on this page. Looking up a novel model-supplied
    # name via EntityRegistry.resolve() would register it as a new identity.
    names = {spec["title"], *spec.get("aliases", [])}
    pages = {page.number: page.text for page in source.document.pages}
    identity = document_parser_identity(source.document)
    for row in source.paper.knowledge_details:
        field = row.get("field")
        if row.get("kind") != kind or not isinstance(field, str) or field not in DETAIL_FIELDS[kind]:
            continue
        if kind != "paper":
            name = row.get("entity")
            if not isinstance(name, str) or name.strip() not in names:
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
    from ..graph.research import LABELS, _dataset_role

    roles = defaultdict(dict)
    for i, (source, claim) in enumerate(spec["claims"], 1):
        quote = " ".join(claim["evidence"]["quote"].split())
        text = " ".join(claim["statement"].split())
        if not text or text not in quote:
            continue
        kind = spec["type"]
        names = [e["name"] for e in claim.get("entities", []) if isinstance(e, dict)
                 and e.get("type") == kind and isinstance(e.get("name"), str) and e["name"].strip()]
        for name in names:
            if registry.resolve(kind, name)["canonical_id"] != spec["id"]:
                continue
            others = [n for n in names if registry.resolve(kind, n)["canonical_id"] != spec["id"]]
            relations = ([_dataset_role(text, name)] if kind == "dataset" else sorted(paper_roles(text, kind, name, others)))
            for relation in filter(None, relations):
                roles[source.source_id].setdefault(LABELS[relation], i)
            if kind == "method":
                for other in others:
                    for child, parent in ((name, other), (other, name)):
                        relation = entity_relation(text, kind, child, parent)
                        if relation:
                            label = f"文中记载 {child} {'改进' if relation == 'IMPROVES_METHOD' else '是其变体，原方法为'} {parent}"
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
        notes = list(current_details(src, spec))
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
            if registry.resolve(kind, item.name)["canonical_id"] != spec["id"]:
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
