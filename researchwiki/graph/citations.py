"""Resolve explicit bibliography entries to source-verified papers in this library."""
from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from ..parsing.registry import parse_document, parser_for_path


_REFERENCES = re.compile(r"(?im)^[ \t]*(?:#{1,3}\s*)?(?:(?:\d+|[ivxl]+)[.、]?\s+)?"
                         r"(?:references(?: and notes)?|bibliography|参考文献)\s*[:：]?[ \t]*$")
_END = re.compile(r"(?m)^[ \t]*(?:(?i:(?:#{1,3}\s*)?(?:appendi(?:x|ces)|supplementary material|"
                  r"acknowledg[e]?ments?|附录|致谢)(?:[ \t]+[^\n]{0,80})?)|"
                  r"[A-Z](?:\.\d+)?[ \t]*\n[A-Z][^\n.,:;]{3,75})[ \t]*$")
_DOI = re.compile(r"(?i)\b10\.\d{4,9}/[-._;()/:a-z0-9]+")
_OWN_DOI = re.compile(r"(?im)^[ \t]*(?:doi\s*[:：]\s*|https?://(?:dx\.)?doi\.org/)"
                      r"(10\.\d{4,9}/[-._;()/:a-z0-9]+)[ \t]*[.]?[ \t]*$")


@dataclass(frozen=True)
class Bibliography:
    header: str
    doi: str
    sections: tuple
    parser_id: str
    parser_version: str


def _parse_bibliography(document) -> Bibliography:
    header = document.pages[0].text if document.pages else ""
    header = re.split(r"(?im)^\s*(?:abstract|introduction|摘要)\b|^\s*(?:references|bibliography|参考文献)\s*$",
                      header[:5000], maxsplit=1)[0]
    dois = {m.group(1).casefold().rstrip(".,;") for m in _OWN_DOI.finditer(header)}
    sections, started = [], False
    for page in document.pages:
        start = 0
        if not started:
            heading = _REFERENCES.search(page.text)
            if not heading:
                continue
            started, start = True, heading.end()
        stop = _END.search(page.text, start)
        end = stop.start() if stop else len(page.text)
        if end > start:
            sections.append((page.number, start, page.text[start:end]))
        if stop:
            break
    return Bibliography(header, next(iter(dois)) if len(dois) == 1 else "", tuple(sections),
                        document.parser_id, document.parser_version)


@lru_cache(maxsize=128)
def _cached_bibliography(path: Path, source_hash: str, parser_id: str, parser_version: str):
    # The caller checks the live file hash before every cache lookup. Key by
    # both immutable bytes and parser version because offsets depend on both.
    return _parse_bibliography(parse_document(path, backend=parser_id))


def _live_bibliography(workspace, database, source_id, validated_documents):
    record = database.get_source(source_id)
    if not record or record.get("deleted_at") or not re.fullmatch("[0-9a-f]{64}", source_id):
        return None
    raw = workspace / str(record.get("raw_path") or "")
    try:
        parser = parser_for_path(raw)
        for key in ((source_id, parser.name), (source_id, "")):
            cached = validated_documents.get(key)
            if cached and cached[0].parser_id == parser.name and cached[0].parser_version == parser.version:
                return _parse_bibliography(cached[0]), record
        digest = hashlib.sha256()
        with raw.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() == source_id:
            return _cached_bibliography(raw, source_id, parser.name, parser.version), record
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def _projection(text):
    """Normalize Unicode/soft line wraps, retaining a map to parser offsets."""
    offsets, chars = [], []
    for match in re.finditer(r"[-\u00ad]\r?\n[ \t]*|.", text, re.S):
        raw = match.group()
        if len(raw) > 1 or raw == "\u00ad":
            continue
        for char in unicodedata.normalize("NFKC", raw).casefold():
            if char.isalnum():
                offsets.append(match.start())
                chars.append(char)
            elif chars and chars[-1] != " ":
                offsets.append(match.start())
                chars.append(" ")
    return "".join(chars), offsets


def _title_bounds(text, start, end):
    # A substring in a longer, differently titled work is not an exact match.
    # APA, ACL and numbered entries commonly delimit the title with a year,
    # a period, quotes, or a numeric marker. Ignore ambiguous free prose.
    left, right = text[:start].rstrip(), text[end:].lstrip()
    return ((not left or left[-1] in '.”“"「《。' or re.search(r"(?:\[\d+\]|\(\d{4}[a-z]?\)[.,]?)$", left))
            and (not right or right[0] in '.?!。”"」》'))


def _supports(section, titles_by_first_word, dois, years):
    projection, offsets = _projection(section)
    for match in _DOI.finditer(section):
        value = match.group().casefold().rstrip(".,;")
        # A closing parenthesis surrounding a DOI is not part of its suffix.
        while value.endswith(")") and value.count(")") > value.count("("):
            value = value[:-1]
        if value in dois:
            yield dois[value], match.start(), match.start() + len(value), "doi"
    for word in re.finditer(r"\S+", projection):
        for title, target_id in titles_by_first_word.get(word.group(), ()):
            last = word.start() + len(title)
            if (not projection.startswith(title, word.start())
                    or last < len(projection) and projection[last] != " "):
                continue
            start, end = offsets[word.start()], offsets[last - 1] + 1
            if _title_bounds(section, start, end):
                # Two editions/preprints can have the same title. An explicit
                # conflicting bibliographic year rules out a title-only match.
                cited = re.search(r"\b((?:19|20)\d\d)[a-z]?\)?[.,]\s*$", section[:start], re.I)
                if cited and years.get(target_id) and years[target_id] != cited[1]:
                    continue
                yield target_id, start, end, "exact_title"


def uploaded_citations(workspace, database, paper_by_source, page_by_pk, metadata, validated_documents):
    """Return only directed, non-self citations with independently live endpoints."""
    if len(paper_by_source) < 2:
        return
    titles, dois, works = defaultdict(set), defaultdict(set), {}
    years = {pk: str(front["year"]) for pk, front in metadata.items()
             if re.fullmatch(r"(?:19|20)\d\d", str(front.get("year") or ""))}
    for source_id, pk in paper_by_source.items():
        entry = _live_bibliography(workspace, database, source_id, validated_documents)
        if not entry:
            continue
        bib, record = entry
        works[pk] = source_id, bib, record
        key = _projection(page_by_pk[pk]["title"])[0].strip()
        header = _projection(bib.header)[0]
        if len(key) >= 12 and (" " + key + " ") in (" " + header.strip() + " "):
            titles[key].add(pk)
        declared = metadata.get(pk, {})
        publisher_doi = str(declared.get("doi") or "").casefold()
        if (declared.get("doi_source") != "publisher_catalog" or declared.get("doi_source_hash") != source_id
                or not _DOI.fullmatch(publisher_doi)):
            publisher_doi = ""
        identities = {value for value in (bib.doi, publisher_doi) if value}
        if len(identities) == 1:
            dois[identities.pop()].add(pk)
    unique_titles = defaultdict(list)
    for key, ids in titles.items():
        if len(ids) == 1:
            unique_titles[key.split()[0]].append((key, next(iter(ids))))
    unique_dois = {key: next(iter(ids)) for key, ids in dois.items() if len(ids) == 1}
    for pk, (source_id, bib, record) in works.items():
        matches = defaultdict(list)
        for page, start, text in bib.sections:
            for target, left, right, basis in _supports(text, unique_titles, unique_dois, years):
                if target == pk:
                    continue
                lo, hi = start + left, start + right
                matches[target].append({"basis": basis, "span": {
                    "source_id": source_id, "original_name": record.get("original_name"),
                    "evidence_text": text[left:right], "page_number": page,
                    "char_start": lo, "char_end": hi, "locator": f"page:{page}#chars={lo}-{hi}",
                    "parser_id": bib.parser_id, "parser_version": bib.parser_version}})
        for target, evidence in matches.items():
            yield pk, target, source_id, evidence
