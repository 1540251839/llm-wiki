"""Per-study reading sections for both basic and attributed shared Wiki pages."""
from collections import defaultdict
import re

from .markup import evidence_citation, page_link
from urllib.parse import urlencode

from ..extraction.evidence import DETAIL_FIELDS, clean_reading_text, current_detail_span, locate_quote
from ..extraction.document_knowledge import resolve_paper_entity, name_key, page_entity_spellings
from ..extraction.paper_fusion import reading_key
from ..graph.roles import LABELS, claim_endpoints, claim_relations
from ..parsing.registry import document_parser_identity
from ..verification.text import sentence_boundaries
from .attribution import dataset_statistics, research_limitation


def original_link(source, page, start, end):
    query = urlencode({"page": page, "start": start, "end": end, **document_parser_identity(source.document)})
    return f"[原文第 {page} 页](/api/documents/{source.source_id}/evidence?{query})"


_COMPARISON_ROLE = re.compile(r"转引|转述|对比参照|作为参照|用作参照|对照参照|secondary (?:source|reference)|"
                              r"reported by|reference for comparison|comparison reference", re.I)
_ATTRIBUTION = re.compile(r"\b(?:original|previously reported|according to|reported by)\b|原始|原版|据.{0,12}(?:报道|报告)", re.I)
_BIBLIOGRAPHY = re.compile(r"\([^()]{0,100}\b(?:19|20)\d{2}[a-z]?\b[^()]{0,20}\)|\[\d+(?:[ ,–-]+\d+)*\]")


def statistic_reference(source, spec, registry, role, value):
    """Link only one matching statistic. Mark secondary use only when the local sentence attributes it."""
    span = locate_quote(source.document, value)
    if span.get("status") != "quote_matched":
        return " · 待核验"
    page = next(p for p in source.document.pages if p.number == span["page"])
    a, b = span["char_start"], span["char_end"]
    # An exact substring inside e.g. "112 samples" cannot locate "12 samples".
    if ((a and page.text[a-1].isascii() and page.text[a-1].isalnum() and page.text[a].isalnum()) or
            (b < len(page.text) and page.text[b].isascii() and page.text[b].isalnum() and page.text[b-1].isalnum())):
        return " · 待核验"
    marker = ""
    if _COMPARISON_ROLE.search(role or ""):
        # A benchmarking paper may measure its own statistics on a prior dataset.
        # Require a prior report in the same sentence before the statistic.
        bounds = sentence_boundaries(page.text)
        start = max(i for i in bounds if i <= a)
        end = min(i for i in bounds if i >= b)
        lead = " ".join(page.text[max(start, a - 260):a].split()).casefold()
        names = page_entity_spellings(spec, source.source_id, getattr(source, "entity_aliases", ()), registry)
        for name in names:
            pattern = re.escape(" ".join(name.split()).casefold())
            bound_name = r"(?<![a-z0-9-])" + pattern + r"(?![a-z0-9-])"
            for match in re.finditer(bound_name, lead):
                after_name = lead[match.end():]
                if (_ATTRIBUTION.search(lead[:match.start()]) and _BIBLIOGRAPHY.match(after_name.lstrip())
                        and not re.search(r"\bwe (?:find|measure|obtain|observe|compute|report)\b|我们(?:测得|观察|发现)", after_name)):
                    marker = "该论文转述 · "
                    if end - start <= 900:
                        a, b = start, end
                    break
            if marker:
                break
    return " · " + marker + original_link(source, page.number, a, b)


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
        if text and (field != "limitation" or research_limitation(text)):
            yield {**row, "text": text}, original_link(source, page, start, end)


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


def render_studies(spec, registry, literal, *, compared=False):
    kind = spec["type"]
    heading = {"method": "所属论文与应用场景", "dataset": "关联论文与用途记录", "topic": "相关论文"}[kind]
    lines = ["## " + heading, "", "以下按来源论文组织。带引用编号的已支持关系与待核验的阅读解读分别展示；原文位置匹配不等于语义审核通过。", ""]
    body_start = len(lines)
    bindings = _roles(spec, registry)
    contributors = spec["contributors"]
    descriptions = {clean_reading_text(description) for _, description, _ in contributors}
    shared_description = next(iter(descriptions)) if len(contributors) > 1 and len(descriptions) == 1 else ""
    if shared_description:
        sources = "、".join(literal(s.paper.title) for s, _, _ in contributors)
        lines.extend(["共同的阅读描述（待核验）：" + literal(shared_description),
                      "抽取来源：" + sources, ""])
    for src, _, role in spec["contributors"]:
        verified = bindings[src.source_id]
        labels = "、".join(f"{literal(label)} {evidence_citation(i)}" for label, i in verified.items())
        target = page_link("paper:" + src.source_id, src.paper.title)
        notes = grouped_details(src, spec, registry)
        if kind == "topic" and not (notes or labels):
            if not compared:
                lines.append("- " + target)
            continue
        lines.extend(["### " + target + " · " + (labels or "相关文献 · 关系类型待核验"), ""])
        details = []
        legacy = {"method": ("description", "role", "principle"), "dataset": ("description", "role", "statistics"), "topic": ()}[kind]
        items = {"method": src.paper.methods, "dataset": src.paper.datasets, "topic": []}[kind]
        # Prefer richer anchored notes to older summaries for the same field.
        missing = {"role": "application" if kind == "method" else "usage", "principle": "principle"}
        seen = set()
        problem = clean_reading_text(src.paper.research_problem)
        if kind != "topic" and problem:
            details.append("- 研究任务：" + literal(problem.split("\n\n")[0]))
        for row, link in notes:
            label = DETAIL_FIELDS[kind][row["field"]]
            parts = (dataset_statistics(row["text"]) if kind == "dataset" and row["field"] == "size"
                     else [(label, row["text"])])
            for label, value in parts:
                details.append("- " + label + "：" + literal(value) + " · " + link)
                seen.add(label)
            seen.add(row["field"])
        for item in items:
            if resolve_paper_entity(registry, getattr(src, "entity_aliases", ()), kind, item.name)["canonical_id"] != spec["id"]:
                continue
            for key in legacy:
                value = clean_reading_text(getattr(item, key))
                if not value or (key == "description" and value == shared_description):
                    continue
                if key == "statistics":
                    for label, statistic in dataset_statistics(value):
                        if label not in seen:
                            reference = statistic_reference(src, spec, registry, item.role, statistic)
                            details.append("- " + label + "：" + literal(statistic) + reference)
                    continue
                field = missing.get(key, "description")
                if field not in seen and not (key == "description" and "definition" in seen):
                    label = "本文中的描述" if key == "description" else DETAIL_FIELDS[kind][field]
                    details.append("- " + label + "：" + literal(value))
                    seen.add(field)
        role = clean_reading_text(role)
        if role and missing["role"] not in seen:
            details.append("- 文献中的用途：" + literal(role))
        if details:
            lines.extend(["**阅读解读（待核验）**", "", *details, ""])
        else:
            lines.append("")
    return [*lines, ""] if len(lines) > body_start else []
