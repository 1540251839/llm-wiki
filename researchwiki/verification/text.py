"""Local evidence checks shared by paper compilation and answer validation."""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from decimal import Decimal, InvalidOperation


# A minus belongs to the following number even when a PDF printer wraps the line.
# Only unambiguous alphabetic continuations lose an ASCII hyphen. Keep compounds
# such as "low-\nrank" and signs, uncertainty, ranges and comparison operators.
_WRAP = re.compile(r"(?<=[A-Za-z\uFB00-\uFB06])(?P<hyphen>[-\u00ad])[ \t]*\r?\n[ \t]*(?=[A-Za-z\uFB00-\uFB06])|(?P<sign>[+−-])[ \t]*\r?\n[ \t]*(?=[\d.])|\s+|[^\s]")
_ENDING = re.compile(r"(?:tions?|sions?|ments?|lution(?:al)?|ization|ations?|ingly|ities|ness)\b", re.I)
_NUMBER = re.compile(
    r"(?:(?P<bound><=|>=|<|>|≤|≥|≈|~|±)\s*)?(?P<value>(?:[+−-]\s*)?(?<![\w.])(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+−-]?\d+)?)"
    r"\s*(?P<unit>(?i:percentage\s+points?\b|percent\b)|个百分点|%|"
    r"(?:ns|µs|μs|ms|s|mm|cm|km|mM|μM|nM|mg|kg|kHz|MHz|GHz|MPa|mPa|mA|μA)\b)?", re.ASCII)
_RANGE = re.compile(r"(?<=\d)\s*[-–—]\s*(?=[+−-]?\d)")
_BOUNDARIES = re.compile(r"[。！？!?]|(?<!\d)\.(?=\s|$)|(?<=\d)\.(?=\s|$)|\n[ \t]*\n")
_ABBREVIATION = re.compile(r"\b(?:e\.g|i\.e|et al|fig|eq|sec|dr|vs)\.$|\b[A-Z]\.$", re.I)
_NEGATION = re.compile(r"\b(?:no|not(?! only)|never|without|cannot|failed to|fails to|lack(?:s|ed)?)\b|n't\b|没有|并非|不能|无证据|未(?=能|发现|提高|降低|改善|采用|使用)", re.I)
_CONDITION = re.compile(r"\b(?:if|only|unless|except|when|assuming|provided that|under|given|may|could|might|hypothesi[sz]e)\b|仅|除非|假设|在.{0,16}(?:下|时)|如果|只有|可能", re.I)
_ATTRIBUTION = re.compile(r"\b(?:prior|previous|earlier|other studies|according to|et al\.|cited|reported by|argued that|reported that|found that|showed that)\b|\[\d|他人|已有研究|先前|此前|据报道|指出|报道|认为", re.I)
_DIRECTION = {
    "up": r"\b(?:increas\w*|improv\w*|higher|greater|above|outperform\w*|exceed\w*)\b|提升|提高|增加|高于|大于|超过",
    "down": r"\b(?:decreas\w*|reduc\w*|lower|less|below|underperform\w*)\b|降低|减少|低于|小于",
}
_SCOPE_LEAD = re.compile(r"\b(?:previous|prior|earlier) (?:work|studies|research)|\b(?:hypothesi[sz]e|assum(?:e|ption)|hypothes(?:is|es)|future work)\b|既有研究|先前研究|假设|未来工作", re.I)


_LATIN_WORD = re.compile(r"[A-Za-z\uFB00-\uFB06]+")
_COMPOUND = re.compile(r"([A-Za-z\uFB00-\uFB06]+)-([A-Za-z\uFB00-\uFB06]+)")


def attested_wraps(pages):
    """A joint spelling must occur elsewhere in the same source. Attested
    hyphenated alternatives take precedence to avoid confusing e.g. re-sign."""
    words, compounds = set(), set()
    for page in pages:
        words.update(m[0].casefold() for m in _LATIN_WORD.finditer(page))
        compounds.update((m[1] + m[2]).casefold() for m in _COMPOUND.finditer(page))
    return words - compounds


def normalized_offsets(text, joined_words=(), *, locate_wraps=False):
    chars, offsets = [], []
    for match in _WRAP.finditer(text):
        value = match.group()
        if match.group("hyphen"):
            left = re.search(r"[A-Za-z\uFB00-\uFB06]+$", text[max(0, match.start() - 80):match.start()])
            right = _LATIN_WORD.match(text, match.end())
            joined = (left[0] + right[0]).casefold() if left and right else ""
            if locate_wraps or value[0] == "\u00ad" or joined in joined_words or _ENDING.match(text, match.end()):
                continue
            value = "-"
        elif match.group("sign"):
            value = match.group("sign").replace("−", "-")
        elif value.isspace():
            if not chars or chars[-1] == " ":
                continue
            value = " "
        elif value in ("−", "﹣", "－"):
            value = "-"
        elif value == "％":
            value = "%"
        for char in value.casefold():
            chars.append(char)
            offsets.append(match.start())
    if chars and chars[-1] == " ":
        chars.pop()
        offsets.pop()
    return "".join(chars), offsets


def numeric_matches(text):
    value = unicodedata.normalize("NFKC", text).replace("−", "-")
    value = _RANGE.sub(" to ", value)
    return list(_NUMBER.finditer(value))


def quantities(text):
    values = []
    for match in numeric_matches(text):
        raw = re.sub(r"\s+", "", match["value"])
        unit = match["unit"] or ""
        if unit.casefold().startswith("percentage") or unit == "个百分点":
            unit = "pp"
        elif unit.casefold() == "percent":
            unit = "%"
        bound = {"<=": "≤", ">=": "≥"}.get(match["bound"], match["bound"]) or ""
        try:
            number = Decimal(raw)
        except InvalidOperation:
            number = raw
        values.append((bound, number, unit))
    return values


def numbers_covered(statement, original):
    return not (Counter(quantities(statement)) - Counter(quantities(original)))


def directions(text):
    return {name for name, pattern in _DIRECTION.items() if re.search(pattern, text, re.I)}


# Use independently recognizable section headers. PDF line endings elsewhere
# may cut a clause immediately after a negation, so they are not boundaries.
_SECTION_LINE = re.compile(
    r"(?m)^[ \t]*(?:(?:\d+(?:\.\d+)*[.)]?\s+)?(?i:abstract|introduction|"
    r"background|datasets?|data collection and annotation|data generation|dataset formation|methods?|methodology|experiments?(?: and results)?|evaluation|discussion|results|"
    r"conclusions?|limitations|references|related work|摘要|引言|方法|实验|结果|结论)|"
    r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)[ \t]*\r?\n"
)


def sentence_boundaries(text):
    ends = [0]
    for match in _BOUNDARIES.finditer(text):
        if match[0] == "." and _ABBREVIATION.search(text[max(0, match.start()-12):match.end()]):
            continue
        ends.append(match.end())
    if ends[-1] != len(text):
        ends.append(len(text))
    return sorted(set(ends).union(m.end() for m in _SECTION_LINE.finditer(text)))


def sentence_key(text, joined_words=()):
    value = normalized_offsets(text, joined_words)[0].strip(' \t\n"“”‘’')
    return value.rstrip(" 。.!！?？")


def context_condition(statement, sentence, joined_words=()):
    """Explain missing qualifiers in an independently located full sentence."""
    target, context = sentence_key(statement, joined_words), sentence_key(sentence, joined_words)
    if not target or target not in context:
        return "paraphrase"
    if target == context:
        return "complete"
    prefix, suffix = context.split(target, 1)
    # Reading a statement from a Markdown list, a labelled abstract or a
    # discourse connector does not discard a factual subject or condition.
    prefix = re.sub(r"^\s*(?:[-*•]|\(\d+\)|\d+[.)]|abstract\s*[:：]|摘要\s*[:：]|for example,|for instance,|例如[，,:：]?)\s*", "", prefix)
    if not prefix.strip() and not suffix.strip(' .,。;；"“”'):
        return "complete"
    omitted = prefix + " " + suffix
    for name, pattern in (("omitted_negation", _NEGATION), ("omitted_condition", _CONDITION),
                          ("omitted_attribution", _ATTRIBUTION)):
        if pattern.search(omitted):
            return name
    return "partial_sentence"


def contextual_lead(previous, statement):
    previous = previous.strip()
    if re.search(r"(?:\b(?:that|whether|unless|if)|假设|除非|如果|表明|认为)\s*[,，:]?$", previous, re.I):
        for reason, pattern in (("omitted_negation", _NEGATION), ("omitted_attribution", _ATTRIBUTION),
                                ("omitted_condition", _CONDITION)):
            if pattern.search(previous):
                return reason
        return "omitted_context"
    if re.search(r"(?:^|\n)(?:\d+(?:\.\d+)*[.)]?\s+)?(?:related work|previous studies|prior work|相关工作)\s*$", previous, re.I):
        return None if _ATTRIBUTION.search(statement) else "omitted_attribution"
    introduces_statement = previous.endswith((":", "：")) or re.search(r"(?:the following|as follows|如下)[.。]$", previous, re.I)
    if introduces_statement and _SCOPE_LEAD.search(previous) and not _SCOPE_LEAD.search(statement):
        return "omitted_context"
    return None


def contextual_tail(sentence, following):
    if re.match(r"\s*(?:however[,，]?\s*)?(?:this (?:only (?:holds|applies)|(?:holds|applies) only)|"
                r"this (?:result|finding|conclusion|effect) (?:only |is (?:only )?(?:valid|observed) (?:only )?(?:when|if|under)|holds only)|"
                r"(?:该|此)(?:结论|发现|结果)(?:仅|只))", following, re.I):
        return "omitted_condition"
    if sentence.rstrip().endswith((".", "!", "?", "。", "！", "？")):
        return None
    if re.match(r"\s*(?:[,，]\s*)?(?:if|unless|when|under|only|except|provided that)\b|\s*(?:仅当|除非|如果)", following, re.I):
        return "omitted_condition"
    return None
