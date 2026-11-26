"""Bind a proposed quote to a unique occurrence in the original parsed paper."""
from __future__ import annotations

import re
from bisect import bisect_left, bisect_right

from ..parsing.registry import document_parser_identity
from .text import (attested_wraps, context_condition, contextual_lead, contextual_tail,
                   normalized_offsets, quantities, sentence_boundaries, sentence_key)


class QuoteGrounder:
    def __init__(self, document):
        self.parser = document_parser_identity(document)
        self.joined_words = attested_wraps(p.text for p in document.pages)
        self.pages = {p.number: (p.text, *normalized_offsets(p.text, self.joined_words), sentence_boundaries(p.text))
                      for p in document.pages}
        # A separate permissive index may establish a physical location for
        # human review. It never confers extractive support.
        self.wrapped_pages = {p.number: normalized_offsets(p.text, locate_wraps=True) for p in document.pages}

    def locate(self, quote, segments=(), reviewed_anchor=None):
        needle = normalized_offsets(str(quote), self.joined_words)[0].strip()
        if not needle or len(needle) > 10000:
            return None, "not_found"
        options = [(needle, ((n, data[1:3]) for n, data in self.pages.items())),
                   (normalized_offsets(str(quote), locate_wraps=True)[0], self.wrapped_pages.items())]
        matches = set()
        for key, pages in options:
            if not key:
                continue
            for page, (text, offsets) in pages:
                start = text.find(key)
                while start >= 0:
                    matches.add((page, offsets[start], offsets[start + len(key) - 1] + 1))
                    if len(matches) > 1 and not segments and not reviewed_anchor:
                        return None, "ambiguous"
                    start = text.find(key, start + 1)
        matches = sorted(matches)
        if len(matches) > 1 and reviewed_anchor in matches:
            matches = [reviewed_anchor]
        elif len(matches) > 1 and segments:
            candidates = [m for m in matches if any(
                s.get("page") == m[0] and s.get("char_start", -1) <= m[1] < m[2] <= s.get("char_end", -1)
                for s in segments)]
            if candidates:
                matches = candidates
        if len(matches) != 1:
            return None, "ambiguous" if matches else "not_found"
        page, start, end = matches[0]
        text = self.pages[page][0]
        return {**self.parser, "quote": text[start:end], "evidence_text": text[start:end],
                "page_number": page, "page": page, "char_start": start, "char_end": end,
                "paragraph": len(re.findall(r"\n[ \t]*\n", text[:start])) + 1, "locator": f"page:{page}#chars={start}-{end}",
                "match": "normalized_exact", "located": True}, "unique"

    def assess(self, statement, evidence):
        """Inspect beyond the requested quote; a quote may begin after 'no evidence that'."""
        raw, text, offsets, ends = self.pages[evidence["page_number"]]
        target = sentence_key(statement, self.joined_words)
        lo, hi = (bisect_left(offsets, evidence[k]) for k in ("char_start", "char_end"))
        start = text.find(target, lo, hi)
        if not target or start < 0:
            return "paraphrase", {}
        if text.find(target, start + 1, hi) >= 0:
            return "ambiguous_statement", {}
        first, last = offsets[start], offsets[start + len(target) - 1] + 1
        opening, closing = bisect_right(ends, first) - 1, bisect_left(ends, last)
        a, b = ends[opening], ends[closing]
        window = raw[a:b]
        result = context_condition(statement, window, self.joined_words)
        if result == "complete":
            previous = raw[ends[max(0, opening-2)]:a].strip()
            following = raw[b:].lstrip()
            if not previous and evidence["page_number"] - 1 in self.pages:
                previous = self.pages[evidence["page_number"] - 1][0][-400:].strip()
            if not following and evidence["page_number"] + 1 in self.pages:
                following = self.pages[evidence["page_number"] + 1][0][:400].lstrip()
            if quantities(statement) != quantities(raw[first:last]):
                result = "numeric_mismatch"
            else:
                result = contextual_lead(previous, statement) or contextual_tail(window, following) or result
        return result, {"page_number": evidence["page_number"], "char_start": a, "char_end": b}
