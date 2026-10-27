"""Opt-in layout-aware PDF parser; keeps old PyMuPDF parser identities intact.

This parser consumes geometric text blocks, orders detected columns, and
classifies likely headings from typography and scholarly section patterns.
It does not perform OCR, claim exact XY-cut equivalence, or invent text spans.
Each emitted DocumentBlock is an exact slice of the *new* layout text stream.
"""
from __future__ import annotations

import hashlib
import re
import statistics
from pathlib import Path
from typing import Any, Dict, List, Tuple, Union

from ..models import DocumentAsset, DocumentBlock, Page, ParsedDocument
from .pdf import _block, build_document_blocks, section_heading
from .quality import assess_document

LAYOUT_PARSER_VERSION = "pymupdf-layout-v1"
_NUMBER = re.compile(r"^(\d+(?:\.\d+){0,4})\.?\s+\S")
_FIGURE = re.compile(r"^(?:figure|fig\.?|table|图|表)\s*\d", re.I)


def _block_text(block: Dict[str, Any]) -> str:
    return "\n".join(
        "".join(str(span.get("text") or "") for span in line.get("spans", ()))
        for line in block.get("lines", ())
    ).strip("\n")


def _column_order(blocks: List[Dict[str, Any]], width: float) -> Tuple[List[Dict[str, Any]], bool]:
    """Column-major within bands separated by wide spanning paragraphs."""
    if not blocks or width <= 0:
        return blocks, False
    middle = width / 2
    margin = width * .04
    left = [b for b in blocks if float(b["bbox"][2]) <= middle + margin]
    right = [b for b in blocks if float(b["bbox"][0]) >= middle - margin]
    if len(left) < 2 or len(right) < 2:
        return sorted(blocks, key=lambda b: (b["bbox"][1], b["bbox"][0])), False

    def sort_band(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        left_col = [b for b in items if float(b["bbox"][2]) <= middle + margin]
        right_col = [b for b in items if float(b["bbox"][0]) >= middle - margin]
        mixed = [b for b in items if b not in left_col and b not in right_col]
        key = lambda b: (b["bbox"][1], b["bbox"][0])
        return sorted(left_col, key=key) + sorted(right_col, key=key) + sorted(mixed, key=key)

    # Wide blocks (title/abstract) are natural read-order barriers.
    barriers = sorted([b for b in blocks if
                       float(b["bbox"][0]) < middle - margin and
                       float(b["bbox"][2]) > middle + margin and
                       float(b["bbox"][2]) - float(b["bbox"][0]) >= width * .55],
                      key=lambda b: (b["bbox"][1], b["bbox"][0]))
    ordered: List[Dict[str, Any]] = []
    pending = list(blocks)
    last_bottom = float("-inf")
    for wide in barriers:
        band = [b for b in pending if b is not wide and
                last_bottom <= b["bbox"][1] < wide["bbox"][1]]
        ordered.extend(sort_band(band))
        for b in band:
            pending.remove(b)
        ordered.append(wide)
        pending.remove(wide)
        last_bottom = max(last_bottom, float(wide["bbox"][3]))
    ordered.extend(sort_band(pending))
    return ordered, True


def _body_font_size(blocks: List[Dict[str, Any]]) -> float:
    sizes = []
    for block in blocks:
        for line in block.get("lines", ()):
            for span in line.get("spans", ()):
                if len(str(span.get("text") or "").strip()) >= 2:
                    try:
                        size = float(span.get("size") or 0)
                        if 3 <= size <= 90:
                            sizes.append(size)
                    except (TypeError, ValueError):
                        continue
    return statistics.median(sizes) if sizes else 11.0


def _heading_candidate(block: Dict[str, Any], body_size: float,
                       page_number: int, page_height: float) -> Tuple[bool, str]:
    lines = [str(line).strip() for line in _block_text(block).splitlines() if line.strip()]
    if len(lines) != 1:
        return False, ""
    title = lines[0]
    if not 3 <= len(title) <= 120 or _FIGURE.match(title) or title.endswith((".", "。", ";", "；", "!", "?")):
        return False, ""
    spans = [span for line in block.get("lines", ()) for span in line.get("spans", ())]
    if not spans:
        return False, ""
    size = max((float(span.get("size") or 0) for span in spans), default=0)
    bold = any("bold" in str(span.get("font") or "").lower() or
               int(span.get("flags") or 0) & 16 for span in spans)
    named = bool(section_heading(title))
    numbered = bool(_NUMBER.match(title))
    big = size >= body_size * 1.18
    # Font alone is unreliable: require style plus an isolated short line.
    first_page_title = page_number == 1 and big and
                       float(block["bbox"][1]) < page_height * .30
    accepted = (named and (bold or big or numbered)) or (
        numbered and (bold or big)) or (big and bold) or first_page_title
    return bool(accepted), title if accepted else ""


def parse_layout_pdf(path: Union[str, Path]) -> ParsedDocument:
    """Recover paragraphs in geometric reading order as an explicit parser version.

    This changes source offsets intentionally: old reviews remain tied to the
    original pymupdf parser, and must never silently inherit this identity.
    """
    try:
        import pymupdf  # type: ignore
    except ImportError:
        import fitz as pymupdf  # type: ignore
    source = Path(path)
    with pymupdf.open(str(source)) as document:
        if document.needs_pass:
            raise ValueError("PDF is encrypted; upload an unlocked copy")
        pages: List[Page] = []
        blocks: List[DocumentBlock] = []
        assets: List[DocumentAsset] = []
        section = "front_matter"
        reordered_pages = 0
        heading_count = 0
        empty_pages = 0
        for page_index, pdf_page in enumerate(document):
            page_number = page_index + 1
            layout = pdf_page.get_text("dict", sort=False)
            original = [b for b in layout.get("blocks", ()) if
                        int(b.get("type", 0)) == 0 and _block_text(b).strip()]
            ordered, reordered = _column_order(original, float(pdf_page.rect.width))
            reordered_pages += int(reordered)
            body_size = _body_font_size(ordered)
            text_parts: List[str] = []
            descriptors: List[Tuple[int, int, Dict[str, Any], bool, str]] = []
            cursor = 0
            for block in ordered:
                value = _block_text(block)
                if not value.strip():
                    continue
                if text_parts:
                    text_parts.append("\n\n")
                    cursor += 2
                start = cursor
                text_parts.append(value)
                cursor += len(value)
                is_heading, heading = _heading_candidate(
                    block, body_size, page_number, float(pdf_page.rect.height))
                descriptors.append((start, cursor, block, is_heading, heading))
            text = "".join(text_parts)
            if not text.strip():
                empty_pages += 1
                text = pdf_page.get_text("text", sort=False)
            page = Page(number=page_number, text=text)
            pages.append(page)
            for start, end, source_block, is_heading, heading in descriptors:
                if is_heading:
                    section = heading
                    heading_count += 1
                bbox = [float(v) for v in source_block.get("bbox", (0, 0, 0, 0))]
                parsed = _block(page, start, end, section, LAYOUT_PARSER_VERSION, bbox)
                if is_heading:
                    parsed.block_type = "heading"
                    parsed.section = heading
                blocks.append(parsed)
            if not descriptors and text.strip():
                blocks.extend(build_document_blocks([page], LAYOUT_PARSER_VERSION))
            for image_index, image in enumerate(pdf_page.get_images(full=True)):
                xref = int(image[0])
                assets.append(DocumentAsset(
                    f"pdf_image_{page_number}_{image_index}_{xref}",
                    f"pdf-image:page/{page_number}/xref/{xref}", page=page_number,
                ))
    parsed = ParsedDocument("\n\n".join(p.text for p in pages), pages=pages, blocks=blocks)
    parsed.assets = assets
    parsed.quality = assess_document(parsed, source_kind="pdf")
    parsed.quality["signals"].update({
        "layout_reordered_pages": reordered_pages,
        "layout_heading_candidates": heading_count,
        "layout_empty_text_pages": empty_pages,
    })
    if empty_pages:
        parsed.quality["issues"].append({
            "code": "layout_pdf_ocr_required", "severity": "warning",
            "message": "Some pages contain no usable text; OCR is not performed by this parser.",
        })
    return parsed
