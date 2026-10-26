"""Offline structural retrieval chunks, independent of large extraction chunks.

Every child and parent is an exact same-page slice. Heading metadata and
rendered Markdown never get prepended to source evidence or alter its offsets.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

CHUNKER_VERSION = "structural-source-v1"


def chunk_settings(config: Optional[Dict[str, Any]] = None) -> Dict[str, int]:
    values = config or {}
    try:
        size = int(values.get("max_chars", 512))
        overlap = int(values.get("overlap_chars", 80))
        parent = int(values.get("parent_chars", 1600))
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Chunk sizes must be finite integers") from exc
    if not 128 <= size <= 10000:
        raise ValueError("max_chars must be between 128 and 10000")
    if not 0 <= overlap < size // 2:
        raise ValueError("overlap_chars must be nonnegative and less than half max_chars")
    if not size <= parent <= 30000:
        raise ValueError("parent_chars must be between max_chars and 30000")
    return {"max_chars": size, "overlap_chars": overlap, "parent_chars": parent}


def chunker_identity(config: Optional[Dict[str, Any]] = None) -> str:
    values = chunk_settings(config)
    return CHUNKER_VERSION + ":" + ":".join(str(values[key]) for key in ("max_chars", "overlap_chars", "parent_chars"))


def _sections(text: str, blocks: Sequence[Any], page_number: int, initial_section: str) -> List[Tuple[int, int, str]]:
    from ..parsing.pdf import section_heading
    inherited = next((str(block.section) for block in blocks
                      if getattr(block, "page", None) == page_number and getattr(block, "section", "")
                      and str(block.section) != "front_matter"), initial_section)
    boundaries: Dict[int, str] = {0: inherited}
    in_fence = False
    offset = 0
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
        if not in_fence:
            heading = section_heading(stripped)
            # A sentence beginning with "Methods" is not a section title.
            if heading and len(stripped) <= 120 and (stripped.startswith("#") or not stripped.endswith((".", "。", "!", "?", "；", ";"))):
                boundaries[offset] = heading
        offset += len(line)
    for block in blocks:
        if (getattr(block, "page", None) == page_number and getattr(block, "block_type", "") == "heading"
                and 0 <= int(block.char_start) < int(block.char_end) <= len(text)
                and text[int(block.char_start):int(block.char_end)] == block.text):
            boundaries[int(block.char_start)] = str(block.section or block.text).strip()
    starts = sorted(boundaries)
    return [(start, starts[index + 1] if index + 1 < len(starts) else len(text), boundaries[start])
            for index, start in enumerate(starts)]


def _cut(text: str, start: int, end: int, maximum: int) -> int:
    stop = min(start + maximum, end)
    if stop == end:
        return end
    minimum = start + maximum // 2
    # Recursive fallbacks: paragraph -> line -> sentence -> token -> hard cap.
    # No normalization or separator reinsertion is permitted here.
    segment = text[minimum:stop]
    for pattern in (r"\n[ \t]*\n+", r"\n", r"(?<=[。！？.!?])(?:\s+|(?=[\u3400-\u9fff]))", r"\s+"):
        matches = list(re.finditer(pattern, segment))
        if matches:
            return minimum + matches[-1].end()
    return stop


def _slices(text: str, start: int, end: int, maximum: int, overlap: int = 0) -> Iterator[Tuple[int, int]]:
    pos = start
    while pos < end:
        while pos < end and text[pos].isspace():
            pos += 1
        if pos >= end:
            return
        stop = _cut(text, pos, end, maximum)
        trimmed = stop
        while trimmed > pos and text[trimmed - 1].isspace():
            trimmed -= 1
        if trimmed > pos:
            yield pos, trimmed
        if stop >= end:
            return
        # Retain bounded overlap without risking an infinite loop on tiny
        # sections; overlap never crosses a heading, parent or page boundary.
        next_pos = max(pos + 1, stop - overlap)
        if overlap:
            # Starting at a nearby token boundary avoids partial identifiers.
            limit = min(stop, next_pos + 32)
            while next_pos < limit and next_pos > 0 and text[next_pos - 1].isalnum() and text[next_pos].isalnum():
                next_pos += 1
        pos = next_pos


def source_chunks(pages: Any, max_chars: int = 512, overlap_chars: int = 80,
                  parent_chars: int = 1600, blocks: Optional[Sequence[Any]] = None) -> Iterator[Dict[str, Any]]:
    values = chunk_settings({"max_chars": max_chars, "overlap_chars": overlap_chars,
                             "parent_chars": max(parent_chars, max_chars)})
    version = chunker_identity(values)
    current_section = "front_matter"
    for page in pages:
        text = str(page.text or "")
        records = []
        parent_index = 0
        for section_start, section_end, section in _sections(text, blocks or [], int(page.number), current_section):
            current_section = section
            for parent_start, parent_end in _slices(text, section_start, section_end, values["parent_chars"]):
                for start, end in _slices(text, parent_start, parent_end, values["max_chars"], values["overlap_chars"]):
                    records.append({
                        "page_number": int(page.number), "chunk_index": len(records),
                        "char_start": start, "char_end": end, "content": text[start:end],
                        "section": section, "parent_index": parent_index,
                        "parent_char_start": parent_start, "parent_char_end": parent_end,
                        "parent_content": text[parent_start:parent_end], "chunker_version": version,
                    })
                parent_index += 1
        for index, record in enumerate(records):
            record["previous_chunk_index"] = index - 1 if index else None
            record["next_chunk_index"] = index + 1 if index + 1 < len(records) else None
            yield record
