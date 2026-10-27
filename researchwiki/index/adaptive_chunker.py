"""WeKnora-inspired adaptive splitting with exact source spans.

Tier selection and validation are compatible in intent with the WeKnora
strategy/profiler/validator modules. Splitting algorithms are Python ports
adapted for the existing ResearchWiki page-local provenance model.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple


@dataclass(frozen=True)
class Chunk:
    content: str
    start: int
    end: int
    context_header: str = ""

    def __post_init__(self) -> None:
        if self.start < 0 or self.end <= self.start or len(self.content) != self.end - self.start:
            raise ValueError("Chunk content and source offsets must agree")

    def embedding_content(self) -> str:
        return (self.context_header + "\n\n" if self.context_header else "") + self.content.strip()


@dataclass(frozen=True)
class SplitConfig:
    size: int = 512
    overlap: int = 80
    strategy: str = "auto"

    def __post_init__(self) -> None:
        if self.size < 1 or self.overlap < 0 or self.overlap >= self.size:
            raise ValueError("Invalid chunk size/overlap")
        if self.strategy not in {"auto", "heading", "heuristic", "recursive", "legacy"}:
            raise ValueError("Unknown chunk strategy")


@dataclass
class DocProfile:
    total_chars: int = 0
    total_lines: int = 0
    markdown_headings: int = 0
    structural_heading_hints: int = 0
    heading_levels: Dict[int, int] = field(default_factory=dict)
    numbered_sections: int = 0
    chapter_markers: int = 0
    all_caps_headings: int = 0
    visual_separators: int = 0
    page_breaks: int = 0
    has_tables: bool = False
    has_code: bool = False

    @property
    def heading_count(self) -> int:
        return self.markdown_headings + self.structural_heading_hints

    @property
    def heading_density(self) -> float:
        return self.heading_count / max(1, self.total_lines)

    @property
    def heuristic_markers(self) -> int:
        return (self.numbered_sections + self.chapter_markers +
                self.all_caps_headings + self.visual_separators + self.page_breaks)


@dataclass
class SplitDiagnostics:
    selected_tier: str
    tier_chain: List[str]
    rejected: List[Dict[str, str]]
    profile: Optional[DocProfile]

    def to_dict(self) -> dict:
        return {"selected_tier": self.selected_tier, "tier_chain": self.tier_chain,
                "rejected": self.rejected,
                "profile": asdict(self.profile) if self.profile is not None else None}


_MD_HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)\s*$")
_NUMBERED = re.compile(r"^(?:\d+(?:\.\d+){1,3}\.?|[IVX]{1,5}\.)[ \t]+\S.{0,160}$", re.I)
_CHAPTER = re.compile(r"^(?:Chapter|Section|Part|Kapitel|Abschnitt|Teil)\s+[\dIVX]+[\s.:]", re.I)
_CJK_CHAPTER = re.compile(r"^第\s*[一二三四五六七八九十百千零〇\d]+\s*(?:章|节|節|部分|篇)")
_CAPS = re.compile(r"^[A-Z][A-Z \-]{3,80}:?$")
_SEPARATOR = re.compile(r"^(?:-{3,}|={3,}|\*{3,}|_{3,})$")
_FENCE = re.compile(r"^\s*(\x60{3,}|~{3,})")
_LINE_END = re.compile(r"\n[ \t]*\n+|\n|(?<=[。！？.!?])(?:\s+|(?=[\u3400-\u9fff]))|\s+")


def _lines(text: str) -> Iterable[Tuple[int, str]]:
    offset = 0
    for line in text.splitlines(keepends=True):
        yield offset, line.rstrip("\r\n")
        offset += len(line)


def _heading_candidates(text: str, hints: Sequence[Tuple[int, int, str]] = ()) -> List[Tuple[int, int, str, bool]]:
    found: Dict[int, Tuple[int, int, str, bool]] = {}
    fence = ""
    for offset, line in _lines(text):
        match_fence = _FENCE.match(line)
        if match_fence:
            marker = match_fence.group(1)
            if not fence:
                fence = marker[0]
            elif fence == marker[0]:
                fence = ""
            continue
        if fence:
            continue
        match = _MD_HEADING.match(line)
        if match:
            found[offset] = (offset, len(match.group(1)), match.group(2).strip(), True)
    for offset, level, title in hints:
        if 0 <= offset < len(text) and title.strip() and offset not in found:
            found[offset] = (offset, max(1, min(6, int(level))), title.strip(), False)
    return sorted(found.values())


def profile_document(text: str, hints: Sequence[Tuple[int, int, str]] = ()) -> DocProfile:
    profile = DocProfile(total_chars=len(text), total_lines=max(1, len(text.splitlines())),
                         page_breaks=text.count("\f"))
    headings = _heading_candidates(text, hints)
    profile.markdown_headings = sum(h[3] for h in headings)
    profile.structural_heading_hints = len(headings) - profile.markdown_headings
    for _, level, _, _ in headings:
        profile.heading_levels[level] = profile.heading_levels.get(level, 0) + 1
    in_fence = False
    for _, line in _lines(text):
        value = line.strip()
        if _FENCE.match(value):
            in_fence = not in_fence
            profile.has_code = True
            continue
        if in_fence or _MD_HEADING.match(value):
            continue
        profile.numbered_sections += bool(_NUMBERED.match(value))
        profile.chapter_markers += bool(_CHAPTER.match(value) or _CJK_CHAPTER.match(value))
        profile.all_caps_headings += bool(_CAPS.match(value))
        profile.visual_separators += bool(_SEPARATOR.match(value))
        profile.has_tables |= value.startswith("|") and value.endswith("|")
    return profile


def select_strategy(profile: Optional[DocProfile], strategy: str = "auto") -> List[str]:
    if strategy == "heading":
        return ["heading", "legacy"]
    if strategy == "heuristic":
        return ["heuristic", "legacy"]
    if strategy in {"legacy", "recursive"}:
        return ["legacy"]
    if strategy != "auto":
        raise ValueError("Unknown chunk strategy")
    if profile is None:
        return ["legacy"]
    tiers: List[str] = []
    if profile.heading_count >= 3 and profile.heading_density > .005:
        tiers.append("heading")
    if (profile.heuristic_markers >= 5 or profile.page_breaks > 0 or
            profile.chapter_markers > 0):
        tiers.append("heuristic")
    return tiers + ["legacy"]


def validate_chunks(chunks: Sequence[Chunk], total_chars: int, target: int) -> str:
    """Return an empty reason for acceptance; otherwise the tier rejection reason."""
    if not chunks:
        return "no chunks produced"
    lengths = [len(chunk.content) for chunk in chunks]
    if len(chunks) == 1 and total_chars > 2 * target:
        return "single chunk for large document"
    tiny_count = sum(length < 50 for length in lengths[:-1])
    if tiny_count > len(chunks) // 4 and tiny_count > 2:
        return "too many tiny chunks"
    if max(lengths) < target // 4 and total_chars > target:
        return "all chunks far below target size"
    if max(lengths) > 2 * target:
        return "chunk exceeds 2x target size"
    return ""


def _protected_spans(text: str) -> List[Tuple[int, int]]:
    patterns = (
        r"(?s)\x60{3}[^\n]*\n.*?\x60{3}",
        r"(?s)~~~[^\n]*\n.*?~~~",
        r"(?s)\$\$.*?\$\$",
        r"(?m)^(?:\|[^\n]*\|\n?){2,}",
        r"!\[[^\]\n]{0,200}\]\([^\)\n]{1,500}\)",
        r"\[[^\]\n]{1,200}\]\([^\)\n]{1,500}\)",
        r"\x60[^\x60\n]+\x60",
    )
    intervals = sorted((m.start(), m.end()) for pattern in patterns
                       for m in re.finditer(pattern, text))
    merged: List[List[int]] = []
    for start, end in intervals:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(a, b) for a, b in merged]


def _safe_cut(text: str, start: int, end: int, size: int,
              protected: Sequence[Tuple[int, int]],
              preferred: Sequence[int] = ()) -> int:
    limit = min(start + size, end)
    if limit == end:
        return end
    minimum = start + max(1, size // 2)
    candidates = [pos for pos in preferred if minimum <= pos <= limit]
    if candidates:
        cut = max(candidates)
    else:
        region = text[minimum:limit]
        matches = list(_LINE_END.finditer(region))
        cut = minimum + matches[-1].end() if matches else limit
    for first, last in protected:
        if first < cut < last:
            if first > start and first >= minimum:
                return first
            if last <= start + size * 2:
                return last
            return limit  # Bounded emergency split for pathological atoms.
    return cut


def _slices(text: str, size: int, overlap: int,
            preferred: Sequence[int] = ()) -> List[Tuple[int, int]]:
    protected = _protected_spans(text)
    pos = 0
    result: List[Tuple[int, int]] = []
    while pos < len(text):
        while pos < len(text) and text[pos].isspace():
            pos += 1
        if pos >= len(text):
            break
        stop = _safe_cut(text, pos, len(text), size, protected, preferred)
        if stop <= pos:
            stop = min(len(text), pos + size)
        trimmed = stop
        while trimmed > pos and text[trimmed - 1].isspace():
            trimmed -= 1
        if trimmed > pos:
            result.append((pos, trimmed))
        if stop >= len(text):
            break
        next_pos = max(pos + 1, stop - overlap)
        if overlap:
            while (next_pos < min(stop, stop - overlap + 32) and
                   next_pos > 0 and text[next_pos - 1].isalnum() and text[next_pos].isalnum()):
                next_pos += 1
        pos = next_pos
    return result


def _legacy(text: str, config: SplitConfig) -> List[Chunk]:
    return [Chunk(text[a:b], a, b) for a, b in _slices(text, config.size, config.overlap)]


def _heading(text: str, config: SplitConfig,
             hints: Sequence[Tuple[int, int, str]]) -> List[Chunk]:
    candidates = _heading_candidates(text, hints)
    if len(candidates) < 2:
        return _legacy(text, config)
    starts = sorted({0, *(c[0] for c in candidates if c[0] > 0)})
    stack: Dict[int, str] = {}
    by_start = {a: (level, name) for a, level, name, _ in candidates}
    output: List[Chunk] = []
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(text)
        if start in by_start:
            level, title = by_start[start]
            stack[level] = title
            for old in list(stack):
                if old > level:
                    del stack[old]
        header = "\n".join("#" * level + " " + stack[level] for level in sorted(stack))
        for inner in _legacy(text[start:end], config):
            output.append(Chunk(inner.content, start + inner.start,
                                start + inner.end, header))
    return output


def _heuristic_boundaries(text: str) -> List[int]:
    result: List[int] = []
    fence = False
    for offset, line in _lines(text):
        value = line.strip()
        if _FENCE.match(value):
            fence = not fence
        elif not fence and (_NUMBERED.match(value) or _CHAPTER.match(value) or
                            _CJK_CHAPTER.match(value) or _CAPS.match(value) or
                            _SEPARATOR.match(value)):
            result.append(offset)
    result.extend(m.end() for m in re.finditer(r"\n{3,}", text))
    result.extend(i for i, char in enumerate(text) if char == "\f")
    protected = _protected_spans(text)
    return sorted({b for b in result if b > 0 and
                   not any(a < b < c for a, c in protected)})


def _heuristic(text: str, config: SplitConfig) -> List[Chunk]:
    boundaries = _heuristic_boundaries(text)
    if not boundaries:
        return _legacy(text, config)
    return [Chunk(text[a:b], a, b)
            for a, b in _slices(text, config.size, config.overlap, boundaries)]


def split_with_diagnostics(text: str, config: SplitConfig,
                           heading_hints: Sequence[Tuple[int, int, str]] = (),
                           ) -> Tuple[List[Chunk], SplitDiagnostics]:
    if not text:
        return [], SplitDiagnostics("legacy", [], [], None)
    profile = profile_document(text, heading_hints) if config.strategy == "auto" else None
    tiers = select_strategy(profile, config.strategy)
    rejected: List[Dict[str, str]] = []
    last: List[Chunk] = []
    for tier in tiers:
        if tier == "heading":
            output = _heading(text, config, heading_hints)
        elif tier == "heuristic":
            output = _heuristic(text, config)
        else:
            output = _legacy(text, config)
        reason = ("chunk source offset mismatch" if
                  any(text[c.start:c.end] != c.content for c in output) else
                  validate_chunks(output, len(text), config.size))
        if not reason:
            return output, SplitDiagnostics(tier, tiers, rejected, profile)
        rejected.append({"tier": tier, "reason": reason})
        last = output
    return last, SplitDiagnostics("legacy", tiers, rejected, profile)


def _merge_headers(parent: str, child: str) -> str:
    if not parent:
        return child
    if not child:
        return parent
    left = parent.splitlines()
    right = child.splitlines()
    while left and right and left[-1] == right[0]:
        right.pop(0)
    return "\n".join(left + right)


def split_parent_child(text: str, parent_config: SplitConfig, child_config: SplitConfig,
                       heading_hints: Sequence[Tuple[int, int, str]] = (),
                       ) -> Tuple[List[Chunk], List[Tuple[Chunk, int]], SplitDiagnostics]:
    parents, diagnostics = split_with_diagnostics(text, parent_config, heading_hints)
    children: List[Tuple[Chunk, int]] = []
    for parent_index, parent in enumerate(parents):
        inner_hints = [(offset - parent.start, level, title)
                       for offset, level, title in heading_hints
                       if parent.start <= offset < parent.end]
        local, _ = split_with_diagnostics(parent.content, child_config, inner_hints)
        for child in local:
            start = parent.start + child.start
            end = parent.start + child.end
            children.append((Chunk(text[start:end], start, end,
                                   _merge_headers(parent.context_header, child.context_header)),
                             parent_index))
    return parents, children, diagnostics
