"""Article-aligned parsing over the existing ParsedDocument page contract.

Rules only propose boundaries. Duplicate numbering (including unresolved TOCs)
blocks import rather than silently assigning an incorrect source span.
"""
from __future__ import annotations

import re
from typing import Mapping

from ..schema import LegalArticle, LegalMetadata, ParsedLaw, SourceSpan, stable_id
from ..retrieval.article_exact import ARTICLE_PATTERN, parse_article_label, canonical_article_label

_PARSER_VERSION = "legal-article-boundary-v1"
_HEADERS = re.compile(r"(?m)^[ \t\u3000]*(?:#{1,6}[ \t]+)?" + ARTICLE_PATTERN)


def parse_law_pages(pages: Mapping[int, str], metadata: LegalMetadata, source_id: str,
                    parser_id: str, parser_version: str) -> ParsedLaw:
    if not pages or any(not isinstance(n, int) or isinstance(n, bool) or n < 1 or not isinstance(t, str)
                        for n, t in pages.items()):
        raise ValueError("pages need positive numbers and original text")
    ordered = sorted(pages.items())
    offsets, fragments, offset = [], [], 0
    for number, text in ordered:
        offsets.append((number, offset, offset + len(text)))
        fragments.append(text)
        offset += len(text) + 2
    text = "\n\n".join(fragments)
    if not text.strip():
        raise ValueError("no text layer: OCR is not run automatically")
    matches = list(_HEADERS.finditer(text))
    if not matches:
        raise ValueError("no reliable article headers; manual structure review required")
    version_id = stable_id("lawver", metadata.law_name.strip(), metadata.version_label.strip(), source_id)
    articles, seen = [], set()
    for position, match in enumerate(matches):
        label = canonical_article_label(match.group().lstrip(" \t\u3000#"))
        base, suffix = parse_article_label(label)
        if label in seen:
            raise ValueError("duplicate article header / unresolved TOC: " + label)
        seen.add(label)
        start = match.start()
        stop = matches[position + 1].start() if position + 1 < len(matches) else len(text)
        # A part/chapter/section heading preceding the next article is not this article's content.
        heading = re.search(r"(?m)^[ \t\u3000]*(?:#{1,6}[ \t]+)?第[零一二三四五六七八九十百千0-9]+[编章节].*$", text[match.end():stop])
        if heading:
            stop = match.end() + heading.start()
        while stop > start and text[stop - 1].isspace():
            stop -= 1
        spans = []
        for page, left, right in offsets:
            a, b = max(start, left), min(stop, right)
            if a < b:
                quote = text[a:b]
                spans.append(SourceSpan(
                    source_span_id=stable_id("span", source_id, parser_id, parser_version, _PARSER_VERSION,
                                             page, a-left, b-left, quote),
                    source_id=source_id, page_number=page, char_start=a-left, char_end=b-left,
                    quote=quote, parser_id=parser_id, parser_version=parser_version))
        articles.append(LegalArticle(article_id=stable_id("article", version_id, label),
                                     law_version_id=version_id, article_label=label,
                                     article_number=base, article_suffix=suffix, text=text[start:stop], spans=spans))
    return ParsedLaw(law_version_id=version_id, source_id=source_id, parser_id=parser_id,
                     parser_version=parser_version, metadata=metadata, articles=articles,
                     warnings=["条款边界为规则解析结果；原文权威性、效力和完整性须人工审核。"])


def parse_registered_document(document, metadata: LegalMetadata, source_id: str) -> ParsedLaw:
    """Reuse researchwiki.parsing.registry.parse_document() output, not a second parser."""
    pages = {page.number: page.text for page in document.pages}
    if len(pages) != len(document.pages):
        raise ValueError("duplicate page numbers")
    return parse_law_pages(pages, metadata, source_id, document.parser_id, document.parser_version)
