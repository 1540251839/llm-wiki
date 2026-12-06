"""Readable excerpts of contiguous original text, without stitching across evidence objects."""
from __future__ import annotations

import re


_REFERENCE_HEADING = re.compile(
    r"^(?:#{1,6}\s*)?(?:(?:\d+(?:\.\d+)*|[IVX]+)\.?\s+)?"
    r"(?:references(?: cited)?|bibliography|literature cited|参考文献)[\s:：.。]*$", re.I,
)
_METADATA = re.compile(r"^(?:abstract|keywords?|摘要|关键词)[ \t]*[:：][ \t]*", re.I)
_LAYOUT_LABEL = re.compile(r"^\s*(?:fig(?:ure)?\.?|table|图|表)\s*\d+[.:：]\s", re.I)
_SENTENCE_END = re.compile(r"""[。！？]+["”’')）\]]*|[.!?]+["”’')）\]]*(?=\s|$|[\u3400-\u9fff])""")
_ABBREVIATION = re.compile(r"\b(?:et al|e\.g|i\.e|fig|eq|sec|dr|vs)\.$", re.I)
_WRAPPED_HOST = re.compile(r"(?<=\bwww\.)[ \t]*\r?\n[ \t]*(?=[\w-]+\.[a-z]{2,}\b)", re.I)
_SOFT_HYPHEN = re.compile(r"(?<=[A-Za-z])[\u00ad-][ \t]*\r?\n[ \t]*(?=[a-z])")
# Keep ambiguous ASCII compound hyphens (e.g. noise-aware); remove clear word continuations.
_WORD_ENDING = re.compile(r"(?:tions?|sions?|ments?|lution(?:al)?|ization|ations?|ingly|ities|ness)\b", re.I)


def display_excerpt(quote, *, joined_words=()):
    def unwrap(match):
        if match.group()[0] == "\u00ad" or _WORD_ENDING.match(quote, match.end()):
            return ""
        if joined_words:
            left = re.search(r"[A-Za-z]+$", quote[:match.start()])
            right = re.match(r"[A-Za-z]+", quote[match.end():])
            if left and right and (left[0] + right[0]).casefold() in joined_words:
                return ""
        return "-"

    text = _WRAPPED_HOST.sub("", _SOFT_HYPHEN.sub(unwrap, quote))
    # Joins affect presentation only; callers keep the original character slice.
    text = re.sub(r"(?<=[\u3400-\u9fff])\s*\n\s*(?=[\u3400-\u9fff])", "", text)
    return " ".join(text.split())


def _sentences(paragraph):
    """Only yield complete, readable sentences; a chunk can start/end mid-word."""
    start = 0
    for mark in _SENTENCE_END.finditer(paragraph):
        sentence = paragraph[start:mark.end()].strip()
        if not sentence or (mark.group() == "." and (_ABBREVIATION.search(sentence)
                            or _WRAPPED_HOST.match(paragraph, mark.end()))):
            continue
        start = mark.end()
        if not 4 <= len(sentence) <= 1000 or mark.group().startswith(("?", "？")):
            continue
        # Continuations at a chunk boundary often start midword or mid-clause.
        # Permit lowercase technical names like mBERT, word2vec and k-means.
        first = re.match(r"[a-z][\w-]*", sentence)
        if first and not re.search(r"[A-Z0-9-]", first[0]):
            continue
        if not re.match(r"""["'“‘(]?(?:[A-Za-z\u3400-\u9fff]|\d+(?:\.\d+)?%?\s+(?:of|out of)\b)""", sentence):
            continue
        if re.match(r"(?:In Proceedings of\b|doi:\s*10\.|https?://)", sentence, re.I):
            continue
        yield sentence


def raw_sentences(content, section=""):
    """Group PDF soft wraps while keeping paragraph, heading, figure and reference boundaries."""
    if _REFERENCE_HEADING.fullmatch(section.strip()):
        return
    paragraph = []
    for line in content.splitlines(keepends=True):
        label = line.strip()
        metadata = _METADATA.match(line)
        # A short title-case line is typically a paper/section heading. Don't
        # absorb it into the next sentence just because the PDF omits blank lines.
        title_line = len(label) <= 100 and label.istitle() and not label.endswith(("-", "\u00ad")) and not re.search(r"[.!?:;。！？]", label)
        separator = (not label or label.startswith(("#", "|", "<!--")) or len(label) < 3
                     or title_line or _LAYOUT_LABEL.match(label) or _REFERENCE_HEADING.fullmatch(label))
        if separator or metadata:
            yield from _sentences("".join(paragraph))
            paragraph.clear()
            if _REFERENCE_HEADING.fullmatch(label):
                return
            if separator:
                continue
            line = line[metadata.end():]
            if label.casefold().startswith(("keyword", "关键词")):
                continue
        paragraph.append(line)
    yield from _sentences("".join(paragraph))
