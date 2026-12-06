"""Offline, front-matter-only bibliography with parser-owned provenance.

Layout is used only to read the header; the source text and evidence offsets are
never reordered. PDF creation dates, filenames and reference years are not facts.
"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, Optional

VERSION = "front-matter-bibliography-2"
_ABSTRACT = re.compile(r"(?im)^\s*(?:abstract|a\s+b\s+s\s+t\s+r\s+a\s+c\s+t|摘\s*要)\s*[:：]?\s*")
_FURNITURE = re.compile(
    r"published as|conference paper at|contents lists available|journal homepage|"
    r"copyright|available online|received|accepted|submitted|last updated|arxiv:|"
    r"doi\s*[:/]|https?://|www\.|issn|proceedings of|vol(?:ume)?\.?\s*\d|"
    r"学报|期刊|收稿|录用|基金|项目编号|作者简介|通讯作者|通信作者", re.I)
_AFFILIATION = re.compile(
    r"university|institute|department|laboratory|school|college|research (?:center|centre)|"
    r"center for|centre for|information security|technology|deepmind|safety|gmbh|"
    r"大学|学院|研究所|实验室|研究院|有限公司|基金|教授|邮箱|邮件|@", re.I)
_BYLINE_ORGANIZATION = re.compile(
    r"\b(?:labs?|research (?:group|team)|ai research|dept|univ|universidad|université|universität)\b"
    r"|^\s*[①-⑳0-9]+\s*[A-Z][^,;]*(?:\bgroup\b|研究组)", re.I)
_CREDENTIAL = re.compile(
    r"^(?:(?:life|graduate|student|senior|associate)\s+)*(?:member|fellow)(?:\s+of\s+(?:the\s+)?ieee)?$",
    re.I)
_SURNAME_PARTICLES = {"de", "del", "da", "di", "van", "von", "der", "den", "dos", "bin", "al", "le"}


def _compact(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


# Deliberately narrow exact masthead matching: a genuine title beginning with
# "Information Fusion ..." is not a journal header.
_JOURNAL_MASTHEADS = (
    "information fusion", "information sciences", "artificial intelligence",
    "knowledge-based systems", "expert systems with applications",
    "pattern recognition", "neural networks",
)

def is_journal_masthead(text: str) -> bool:
    value = _compact(str(text or "")).casefold().strip(" .·")
    return any(value == name or re.fullmatch(
        re.escape(name) + r"\s+\d+\s*(?:\(\d{4}\))?(?:\s+\d+(?:[-–]\d+)?)?", value)
        for name in _JOURNAL_MASTHEADS)


def _is_title(text: str) -> bool:
    value = _compact(text)
    furniture = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", value)
    return (8 <= len(value) <= 300 and not is_journal_masthead(value) and not _FURNITURE.search(furniture)
            and not _AFFILIATION.search(value) and not re.search(r"[@©]|^\d+\s", value)
            and not re.fullmatch(r"[\d\s,.:;()/_-]+", value)
            and not re.match(r"^(?:abstract|introduction|keywords|摘要|关键词)\b", value, re.I))


def _span(document: Any, quote: str) -> Dict[str, Any]:
    pages = document.pages or []
    for page in pages[:1]:
        start = page.text.find(quote)
        if start >= 0:
            return {"page": page.number, "char_start": start,
                    "char_end": start + len(quote), "quote": quote}
        if quote.strip():
            pattern = r"\s+".join(re.escape(token) for token in quote.split())
            match = re.search(pattern, page.text)
            if match:
                return {"page": page.number, "char_start": match.start(),
                        "char_end": match.end(), "quote": match.group(0)}
    # Text-only smoke documents can lack explicit Page records.
    if not pages and quote in document.text:
        start = document.text.index(quote)
        return {"page": 1, "char_start": start, "char_end": start + len(quote), "quote": quote}
    return {}


def _pdf_header(path: Optional[Path]) -> Dict[str, Any]:
    if not path or path.suffix.lower() != ".pdf":
        return {}
    try:
        try:
            import pymupdf
        except ImportError:
            import fitz as pymupdf
        with pymupdf.open(str(path)) as pdf:
            if not len(pdf) or pdf.needs_pass:
                return {}
            page = pdf[0]
            lines = []
            for block in page.get_text("dict").get("blocks", []):
                for line in block.get("lines", []):
                    # Rotated arXiv stamps can have the largest font on a page.
                    if abs(line.get("dir", (1, 0))[1]) > .1:
                        continue
                    spans = line.get("spans", [])
                    text = "".join(str(item.get("text", "")) for item in spans).strip()
                    if not text or line["bbox"][1] > page.rect.height * .55:
                        continue
                    lines.append({"text": text, "bbox": line["bbox"],
                                  "size": max(float(item.get("size", 0)) for item in spans)})
            # Superscripts in adjacent author columns can shift a baseline across
            # a rounding boundary. Order each physical row from left to right.
            rows = []
            for line in sorted(lines, key=lambda item: item["bbox"][1]):
                if not rows or line["bbox"][1] - rows[-1][0]["bbox"][1] > 3:
                    rows.append([])
                rows[-1].append(line)
            return {"lines": [line for row in rows for line in sorted(row, key=lambda item: item["bbox"][0])],
                    "metadata_title": str((pdf.metadata or {}).get("title") or "")}
    except (OSError, ValueError, RuntimeError, ImportError):
        return {}


def _layout_title(header: Dict[str, Any]) -> tuple[str, list[Dict[str, Any]]]:
    candidates = [row for row in header.get("lines", [])
                  if not is_journal_masthead(row["text"]) and not _FURNITURE.search(row["text"]) and not _AFFILIATION.search(row["text"])
                  and not re.match(r"^(?:abstract|摘要|keywords|关键词)$", row["text"], re.I)
                  and len(row["text"]) >= 5]
    if not candidates:
        return "", []
    size = max(row["size"] for row in candidates)
    large = [row for row in candidates if row["size"] >= size * .94]
    first = large[0]
    band = [row for row in large if first["bbox"][1] - 2 <= row["bbox"][1] <= first["bbox"][1] + size * 3.5]
    value = _compact(" ".join(row["text"] for row in band)).rstrip(" ✩⋆†‡")
    # Without a larger title font, prefer the more conservative textual path.
    body_sizes = [row["size"] for row in header.get("lines", []) if row not in band]
    if body_sizes and size < min(body_sizes) * 1.1:
        return "", []
    return (value, band) if _is_title(value) else ("", [])


def _clean_author(value: str) -> str:
    value = re.sub(r"[⁰¹²³⁴⁵⁶⁷⁸⁹①-⑳*∗†‡✉✩⋆]", " ", value)
    # Some PDF fonts emit the spacing diaeresis before its vowel.
    value = unicodedata.normalize("NFC", re.sub(r"¨([aeiouAEIOU])", "\\1" + "\u0308", value))
    # "Name,1,2 Next Name" uses affiliation marks as the author separator.
    value = re.sub(r"(?<=[^\W\d_]),\s*\d+(?:\s*,\s*\d+)*(?=\s|,|$)", ", ", value)
    value = re.sub(r"(?<=[^\W\d_])\d+(?:\s*[,，]\s*\d+)*", "", value)
    value = re.sub(r"\s+\d+(?:\s*[,，]\s*\d+)*\s*$", "", value)
    value = _compact(value).strip(" ,;，；、")
    if re.fullmatch(r"[\u3400-\u9fff\s·]{2,12}", value):
        value = re.sub(r"\s+", "", value)
    return value


def _name(value: str) -> bool:
    if (_AFFILIATION.search(value) or _FURNITURE.search(value) or _CREDENTIAL.fullmatch(value)
            or is_journal_masthead(unicodedata.normalize("NFKC", value))
            or re.match(r"^(?:[IVX]+\.|\d+[.)])\s+(?:introduction|background|abstract|methodology)\b", value, re.I)):
        return False
    if re.fullmatch(r"[\u3400-\u9fff]{2,4}(?:·[\u3400-\u9fff]{2,8})?", value):
        return value not in {"研究方法", "研究背景", "数据分析", "主要作者", "论文标题"}
    tokens = value.split()
    if not 2 <= len(tokens) <= 6:
        return False
    for token in tokens:
        if token.lower() in _SURNAME_PARTICLES:
            continue
        if not token[0].isupper() or not all(char.isalpha() or char in ".-'’" for char in token):
            return False
    return True


def _names(value: str) -> list[str]:
    # Remove affiliation references before splitting commas (e.g. Zou1,2).
    # An entire institutional row belongs together. Splitting it on commas
    # first used to promote cities, lab names and research fields to authors.
    organization = [match.start() for pattern in (_AFFILIATION, _BYLINE_ORGANIZATION)
                    if (match := pattern.search(value))]
    if organization:
        # For a byline and institution on the same row retain names preceding
        # the institutional clause, but ignore later fragments such as cities.
        prefix = re.split(r"[,;，；]", value[:min(organization)])
        value = ",".join(prefix[:-1])
    cleaned = _clean_author(value)
    items = re.split(r"[,;，；、]|\s+(?:and|&)\s+", cleaned)
    if len(items) == 1 and re.fullmatch(r"[\u3400-\u9fff\s\d*†‡]+", value):
        groups = re.findall(r"[\u3400-\u9fff]{2,4}(?:\s*\d+)?", value)
        if len(groups) > 1:
            items = groups
    names = [_clean_author(item) for item in items]
    return list(dict.fromkeys(name for name in names if _name(name)))


def _years(document: Any, first_page: str, front: str) -> tuple[Optional[int], Dict[str, Any]]:
    candidates = []
    history = []
    for line in first_page.splitlines():
        line = line.strip()
        values = re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", line)
        if not values:
            continue
        year = int(values[0])
        lower = line.casefold()
        publication = re.search(r"(?:published|publication date|available online|出版|发表)[^;；\n]{0,70}?((?:19|20)\d{2})(?!\d)", lower)
        journal_volume = re.match(r"[a-z][a-z &.-]{3,70}\s+\d+\s*\(((?:19|20)\d{2})\)", lower)
        if re.search(r"last updated|revised|received|accepted|收稿|录用|修回|更新", lower):
            history.append({"year": year, "kind": "revision_or_editorial_date", **_span(document, line)})
            if not publication:
                continue
        priority, kind = None, ""
        if re.match(r"(?:publication year|year|出版年(?:份)?|发表年(?:份)?|年份)\s*[:：]", lower):
            priority, kind = 0, "explicit_publication_year"
        elif re.search(r"published as a conference paper|conference|proceedings|学报|journal", lower) and line in front:
            if publication:
                year = int(publication.group(1))
            priority, kind = 1, "publication_header"
        elif publication and line in front:
            year = int(publication.group(1))
            priority, kind = 2, "publication_date"
        elif journal_volume and line in front:
            year = int(journal_volume.group(1))
            priority, kind = 1, "journal_volume_year"
        elif re.search(r"©|\bcopyright\s*(?:\(c\)\s*)?(?:19|20)\d{2}", lower):
            priority, kind = 3, "copyright"
        elif re.search(r"originally submitted|first submitted|首次提交", lower) and line in front:
            priority, kind = 4, "first_submission"
        if priority is not None:
            candidates.append({"value": year, "priority": priority, "rule": kind,
                               "confidence": "high" if priority < 3 else "medium", **_span(document, line)})
    # The arXiv identifier describes initial submission, not the date of v2/v4.
    for match in re.finditer(r"(?im)arxiv\s*:\s*(\d{2})(\d{2})\.\d{4,5}(?:v\d+)?[^\n]*", first_page):
        if not 1 <= int(match.group(2)) <= 12:
            continue
        value = int(match.group(1)) + (1900 if int(match.group(1)) >= 91 else 2000)
        candidates.append({"value": value, "priority": 4, "rule": "arxiv_first_submission",
                           "confidence": "high", **_span(document, match.group(0))})
    selected, conflict = None, False
    if candidates:
        best = min(row["priority"] for row in candidates)
        strongest = [row for row in candidates if row["priority"] == best]
        values = {row["value"] for row in strongest}
        if len(values) == 1:
            selected = strongest[0]
        else:
            conflict = True
    return (selected["value"] if selected else None,
            {"status": "conflict" if conflict else ("identified" if selected else "missing"),
             "selected": selected, "candidates": candidates, "date_history": history})


def extract_bibliography(document: Any, source_path: Optional[Path] = None) -> Dict[str, Any]:
    first = document.pages[0].text if document.pages else (document.text or "")
    marker = _ABSTRACT.search(first)
    front = first[:marker.start()] if marker else first[:2500]
    header = _pdf_header(source_path)
    title, band = _layout_title(header)
    title_rule = "pdf_title_layout" if title else ""
    explicit = re.search(r"(?im)^\s*(?:title|论文标题|题目)\s*[:：]\s*(.+)$", front)
    if explicit and _is_title(explicit.group(1)):
        title, title_rule, band = _compact(explicit.group(1)), "explicit_title", []
    marked = re.search(r"(?m)^\s*#\s+(.+)$", front)
    if not title and marked and _is_title(marked.group(1)):
        title, title_rule = _compact(marked.group(1)), "markdown_title"
    # PDF metadata is a candidate only when its full wording can be located
    # in the front matter; never trust arbitrary creator metadata.
    meta = _compact(header.get("metadata_title", ""))
    if not title and _is_title(meta) and meta in _compact(front) and _span(document, meta):
        title, title_rule = meta, "pdf_metadata_matched_front_matter"
    # Fallback text path joins all title lines up to a recognizable author line.
    if not title:
        rows = [line.strip() for line in front.splitlines() if line.strip()]
        chosen = []
        for line in rows[:32]:
            if chosen and (_names(line) or _AFFILIATION.search(line) or re.match(r"(?i)authors?\s*[:：]|作者\s*[:：]", line)
                           or (re.fullmatch(r"[A-Za-z]+", line) and not line.isupper())):
                break
            if is_journal_masthead(line) or _FURNITURE.search(line) or _AFFILIATION.search(line):
                if chosen:
                    break
                continue
            if _is_title(line) or (chosen and len(line) > 4):
                chosen.append(line)
            if len(chosen) >= 4:
                break
        candidate = _compact(" ".join(chosen))
        if _is_title(candidate):
            title, title_rule = candidate, "front_matter_title"
    authors, quotes = [], []
    labelled = re.search(r"(?im)^\s*(?:authors?|作者)\s*[:：]\s*(.{2,250})$", front)
    if labelled:
        authors = _names(labelled.group(1))
        if not authors:
            tokens = [_clean_author(raw) for raw in re.split(r"[,;，；、]", labelled[1])]
            if all(re.fullmatch(r"[A-Z][A-Za-z'-]{1,40}", item)
                   and not _AFFILIATION.search(item) and not _FURNITURE.search(item) for item in tokens):
                authors = tokens
        quotes = [labelled.group(0).strip()] if authors else []
    elif band:
        bottom = max(row["bbox"][3] for row in band)
        abstract_rows = [row for row in header.get("lines", []) if _ABSTRACT.match(row["text"])]
        end = min((row["bbox"][1] - 2 for row in abstract_rows if row["bbox"][1] > bottom), default=bottom + 160)
        for row in header.get("lines", []):
            if bottom - 2 <= row["bbox"][1] < end:
                names = _names(row["text"])
                if names:
                    authors.extend(names)
                    quotes.append(row["text"])
    else:
        # An unlabeled author must be in the title-to-abstract header window.
        started = False
        for line in front.splitlines():
            raw = line.strip()
            if raw and (_compact(raw) in title or explicit and raw == explicit[0].strip()
                        or marked and raw == marked[0].strip()):
                started = True
                continue
            if started:
                names = _names(raw)
                if names:
                    authors.extend(names)
                    quotes.append(raw)
    authors = list(dict.fromkeys(authors))[:40]
    year, year_provenance = _years(document, first, front)
    provenance = {
        "version": VERSION,
        "title": {"status": "identified" if title else "missing", "rule": title_rule,
                  "confidence": "high" if band or explicit else "medium",
                  "evidence": [_span(document, row["text"]) for row in band] if band else [_span(document, title)] if title else []},
        "authors": {"status": "identified" if authors else "missing", "rule": "labelled_authors" if labelled else "front_matter_author_lines",
                    "confidence": ("high" if labelled else "medium") if authors else "none",
                    "evidence": [span for quote in quotes if (span := _span(document, quote))]},
        "year": year_provenance,
    }
    return {"title": title, "authors": authors, "year": year, "provenance": provenance}
