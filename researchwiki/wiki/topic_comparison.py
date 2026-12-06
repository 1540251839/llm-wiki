"""Compare source-owned paper contributions, linking each cell to its original text."""
import re

from ..extraction.document_knowledge import name_key, page_entity_spellings
from ..extraction.evidence import current_detail_span
from ..parsing.registry import document_parser_identity
from ..qa.excerpts import display_excerpt, raw_sentences
from ..qa.paper_reading import sections
from ..verification.text import attested_wraps, normalized_offsets
from . import refine
from .applications import current_details, original_link
from .markup import page_link


# Only author contributions in a bounded abstract qualify for an extractive method cell.
# A description of someone else's model elsewhere in a paper is not a study design.
_OWN_METHOD = re.compile(
    r"\bwe (?:thus |here |therefore )?(?:propose|present|introduce|develop)\b|"
    r"\bthis (?:paper|study|work) (?:presents|proposes|introduces|develops)\b|"
    r"\bthe proposed (?:method|model|approach|framework) (?:uses|is based|combines|learns)\b|"
    r"\b(?:model|method|network|framework) is proposed\b|"
    r"(?:我们|本文|本研究)(?:提出|设计|开发|采用)", re.I,
)
_GAP = re.compile(r"\b(?:challenge|problem|difficult|limitation|fail to|ignore|seldom)\b|挑战|问题|困难|忽略", re.I)


def _paper_reading(config, source):
    """Use a current, attributed Chinese reading, or a sentence from this author's abstract."""
    cells = {}
    article = refine.paper_article(config, source)
    for row in (article or {}).get("items", []):
        column = {"method_overview": "method", "research_problem": "problem"}.get(row["field"])
        if column and column not in cells and all(r["source_id"] == source.source_id for r in row["refs"]):
            links = [original_link(source, r["page_number"], r["char_start"], r["char_end"]) for r in row["refs"]]
            cells[column] = row["text"], list(dict.fromkeys(links))
    if len(cells) == 2 or source.paper.extraction_mode == "basic":
        return cells

    vocabulary = attested_wraps(page.text for page in source.document.pages)
    # Only complete sentences and exact parser-owned offsets can be linked.
    excerpts = {}
    names = {part.casefold() for item in source.paper.methods
             for part in re.split(r"[()（）]", item.name) if len(part.strip()) >= 3}
    for page, start, end, role, _ in sections(source.document.pages[:2]):
        if role != "overview":
            continue
        content = page.text[start:end]
        for sentence in raw_sentences(content):
            text = normalized_offsets(sentence, vocabulary)[0].strip()
            if not 12 <= len(text) <= 500:
                continue
            if _OWN_METHOD.search(text):
                column = "method"
            elif _GAP.search(text):
                column = "problem"
            else:
                continue
            if column in cells:
                continue
            offset = content.find(sentence)
            # Among author statements favour one naming a method over a generic
            # "we present a novel approach". No new claim is assembled across sentences.
            score = int(column == "method" and any(name.strip() in text for name in names))
            if offset >= 0 and (column not in excerpts or score > excerpts[column][0]):
                a = start + offset
                excerpts[column] = score, display_excerpt(sentence, joined_words=vocabulary), [
                    original_link(source, page.number, a, a + len(sentence))]
    cells.update({column: (text, links) for column, (_, text, links) in excerpts.items()})

    # Old caches sometimes contain only a located research-problem or methodology quote.
    pages = {page.number: page.text for page in source.document.pages}
    for span in source.paper.field_evidence:
        if not isinstance(span, dict):
            continue
        column = {"research_problem": "problem", "methodology": "method"}.get(span.get("field"))
        if column and column not in cells and current_detail_span(span, pages, document_parser_identity(source.document)):
            text = normalized_offsets(span["quote"], vocabulary)[0].strip()
            if 12 <= len(text) <= 500 and (column != "method" or _OWN_METHOD.search(text)):
                link = original_link(source, span["page"], span["char_start"], span["char_end"])
                cells[column] = display_excerpt(span["quote"], joined_words=vocabulary), [link]
    return cells


def render_comparison(config, spec, registry, literal, paper_readings):
    contributors = [src for src, _, _ in spec["contributors"]]
    if len(contributors) < 2:
        return []
    rows = []
    for source in contributors:
        cells = {}
        for row, link in current_details(source, spec, registry):
            column = {"route": "method", "problem": "problem"}.get(row["field"])
            if column:
                cells.setdefault(column, (row["text"], [link]))
        names = {name_key(name) for name in page_entity_spellings(
            spec, source.source_id, source.entity_aliases, registry)}
        title = name_key(source.paper.title)
        primary = source.paper.topics[:1]
        if (primary and name_key(primary[0]) in names) or any(
            re.search(r"(?<![a-z0-9])" + re.escape(name) + r"(?![a-z0-9])", title) for name in names if name
        ):
            if source.source_id not in paper_readings:
                paper_readings[source.source_id] = _paper_reading(config, source)
            for key, value in paper_readings[source.source_id].items():
                cells.setdefault(key, value)
        rows.append((source, cells))

    headings = {"problem": "研究问题", "method": "方法与研究设计"}
    columns = [key for key in headings if sum(key in cells for _, cells in rows) >= 2]
    if not columns:
        return []

    lines = ["## 论文路线对照", "", "按来源论文对照研究设计。表内阅读解读或原文摘句均可回查，空项表示当前缺少可定位的材料。", "",
             "| 来源论文 | " + " | ".join(headings[key] for key in columns) + " |",
             "| " + " | ".join(["---"] * (1 + len(columns))) + " |"]
    for source, cells in rows:
        fields = [page_link("paper:" + source.source_id, source.paper.title)]
        for key in columns:
            if key in cells:
                prose, links = cells[key]
                fields.append(" ".join(literal(prose).split()).replace("|", "｜") + " · " + " · ".join(links))
            else:
                fields.append("—")
        lines.append("| " + " | ".join(fields) + " |")
    return [*lines, ""]
