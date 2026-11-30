"""Map verified parser offsets to physical PDF regions without changing stored offsets.

Whitespace-only normalization is permitted; repeated text is resolved by the
full page stream (or a parser-owned block), never by the first search hit.
Coordinates are normalized to the rotated CropBox viewport used by PDF.js.
"""
from __future__ import annotations

import math

import pymupdf


def _characters(text):
    return [(i, ch) for i, ch in enumerate(text) if not ch.isspace()]


def _glyph_lines(page):
    raw = page.get_text("rawdict", flags=pymupdf.TEXTFLAGS_TEXT, sort=False)
    lines = []
    for block in raw.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            chars = []
            for span in line.get("spans", []):
                for char in span.get("chars", []):
                    for value in char.get("c", ""):
                        if not value.isspace():
                            chars.append((value, char.get("bbox")))
            if chars:
                lines.append(chars)
    return lines


def _rect(page, coords):
    if not coords or len(coords) != 4 or not all(math.isfinite(x) for x in coords):
        return None
    rect = (pymupdf.Rect(coords) * page.rotation_matrix) & page.rect
    if rect.is_empty or page.rect.width <= 0 or page.rect.height <= 0:
        return None
    return [round(max(0.0, min(1.0, v)), 7) for v in (
        (rect.x0 - page.rect.x0) / page.rect.width,
        (rect.y0 - page.rect.y0) / page.rect.height,
        (rect.x1 - page.rect.x0) / page.rect.width,
        (rect.y1 - page.rect.y0) / page.rect.height)]


def _exact_boxes(page, text, lines, start, end):
    indexed = _characters(text)
    glyphs = [(i, char, box) for i, line in enumerate(lines) for char, box in line]
    if len(indexed) != len(glyphs) or any(c != g[1] for (_, c), g in zip(indexed, glyphs)):
        return None
    by_line = {}
    for (offset, _), (line, _, box) in zip(indexed, glyphs):
        if not start <= offset < end:
            continue
        if not box or _rect(page, box) is None:
            return None
        rect = pymupdf.Rect(box)
        by_line[line] = by_line[line] | rect if line in by_line else rect
    result = [_rect(page, box) for box in by_line.values()]
    return result if result and all(result) and len(result) <= 250 else None


def locate_pdf_span(content, document, number, start, end):
    """Return text, block, or page granularity; never fabricate a rectangle."""
    fallback = {"granularity": "page", "rects": [], "reason": "mapping_unavailable"}
    if document.parser_id not in {"pymupdf", "pymupdf-layout"}:
        return fallback
    parsed = next((p for p in document.pages if p.number == number), None)
    if not parsed or not (0 <= start < end <= len(parsed.text)) or not parsed.text[start:end].strip():
        return fallback
    try:
        with pymupdf.open(stream=content, filetype="pdf") as pdf:
            page = pdf[number - 1]
            lines = _glyph_lines(page)
            boxes = _exact_boxes(page, parsed.text, lines, start, end)
            if boxes:
                return {"granularity": "text", "rects": boxes}
            # Layout-aware parsers may reorder columns; align within verified blocks.
            wanted = {i for i in range(start, end) if not parsed.text[i].isspace()}
            covered, precise, blocks = set(), [], []
            all_exact = True
            for block in document.blocks:
                if block.page != number or not block.bbox or block.parser_version != document.parser_version:
                    continue
                lo, hi = max(start, block.char_start), min(end, block.char_end)
                if lo >= hi or parsed.text[block.char_start:block.char_end] != block.text:
                    continue
                positions = {i for i in range(lo, hi) if i in wanted}
                if not positions:
                    continue
                if covered & positions:
                    return fallback
                box = _rect(page, block.bbox)
                if box is None:
                    return fallback
                covered.update(positions)
                blocks.append(box)
                region = pymupdf.Rect(block.bbox)
                region += (-0.5, -0.5, 0.5, 0.5)
                local = [[(c, b) for c, b in line if b and region.contains(pymupdf.Rect(b))]
                         for line in lines]
                exact = _exact_boxes(page, block.text, local, lo - block.char_start, hi - block.char_start)
                if exact:
                    precise.extend(exact)
                else:
                    all_exact = False
            if wanted and covered == wanted and blocks:
                if all_exact and precise and len(precise) <= 250:
                    return {"granularity": "text", "rects": precise}
                if len(blocks) <= 250:
                    return {"granularity": "block", "rects": blocks}
    except (RuntimeError, ValueError, IndexError, TypeError, OSError):
        pass
    return fallback
