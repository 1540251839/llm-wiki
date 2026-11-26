"""Check bilingual, named inventory counts using the nouns attached to each number."""
from __future__ import annotations

import re

from .excerpts import display_excerpt

# A count can be checked locally only when the complete answer is a simple
# inventory of one named resource. Preserve the role of each count, so values
# exchanged between tests, classes, languages, etc. cannot match.
_NOUNS = {
    "functional_test": r"functional tests?|功能(?:性)?测试(?:项)?",
    "class": r"classes|categories|类(?:别)?",
    "group": r"groups?|组",
    "language": r"languages?|种语言|语言",
    "dataset": r"datasets?|数据集",
}
_VALUE = r"(?:0|[1-9][0-9]{0,14})"
_UNIT = "(?:" + "|".join(_NOUNS.values()) + ")"
_SEP = r"\s*(?:个|项|种)?\s*"
_TOKEN = _VALUE + _SEP + _UNIT
_COUNT = re.compile(f"({_VALUE}){_SEP}({_UNIT})", re.I)
_SUBJECT = r"(?P<name>(?:(?:英语|英文|中文|汉语|法语|德语|西班牙语)(?:版)?\s*)?[A-Za-z][A-Za-z0-9-]*(?: [A-Za-z][\w-]*){0,4}?)"
_INTRO = r"(?:\s+(?:comprises|contains|includes|has|consists of)\s+|\s*(?:一?共|总共|总计)?\s*(?:包含|包括|设有|设置了|涵盖|有)\s*)"
_JOIN = r"(?:\s*[,，、]\s*)?\s*(?:grouped into|divided into|across|in|covering|(?:并|并且)?(?:分为|划分为|归为|涵盖|覆盖|分属|分成))\s*"
_INVENTORY = re.compile(_SUBJECT + _INTRO + "(?P<first>" + _TOKEN +
                        ")(?P<join>" + _JOIN + ")(?P<second>" + _TOKEN + ")", re.I)
_STOP = re.compile(r'[.!?。！？](?:["”’]?(?=\s|$|[\u3400-\u9fff]))')
_ABBREVIATION = re.compile(r"\b(?:et al|e\.g|i\.e|fig|sec|dr|vs)\.$", re.I)
_SCOPED = re.compile(r"\b(?:hypothetic\w*|hypothes\w*|assum\w*|counterfactual|scenario|fiction\w*|"
                     r"alleg\w*|suppos\w*|imagin\w*|conditional|mistak\w*|incorrect|false\w*|falsif\w*|untrue|wrong|contrar\w*|disput\w*|opposite|unconfirm\w*|deny|denied|reject\w*|misquot\w*|"
                     r"erroneous|mislead\w*|retract\w*|disprov\w*|unverified|outdated|hypothesis|"
                     r"claims?|according|previous|prior|would|only|unless|not|no|never|instead|restricted|solely)\b|"
                     r"假设|反事实|设想|声称|据称|先前|不实|错误|有误|不成立|仅|只有|并非|未获|被否定|不准确|误引", re.I)
_ATTRIBUTED = re.compile(r"\b(?:said|says?|reported?|wrote|asserted?|believed?|alleged|quoted?|proposed?|suggested?|claimed?|argued?)\b|陈述|声称|表示|认为|引述", re.I)
_DEFINING_SCOPE = re.compile(r"^(?:(?:but|however|in fact)[,，]?\s*)?(?:"
                             r"(?:under|when|without|except|provided that|if)\b|"
                             r"(?:this|it|the (?:result|claim|finding)) (?:holds|applies|is valid) (?:under|when)|"
                             r"(?:the|both|these|those) (?:figures|numbers|totals|counts) (?:refer|apply) to|"
                             r"但|不过|实际上|仅当|除非|前提|只有)", re.I)
_ASIDE = re.compile(r'\s*[（(]原文\s*[:：]\s*[“"](.+?)[”"]\s*[）)]\s*$', re.S)
_QUOTE_SUFFIX = re.compile(r'\s*[,，]\s*原文(?:为|是|称|写道|指出)?\s*[:：]?\s*[“"]([^”"]+)[”"]\s*$')


_QUOTED_FIRST = re.compile(r'^原文(?:称|写道|指出)\s*[:：]?\s*[“"]([^”"]+)[”"]\s*[,，]\s*(?:因此|即|也就是说)\s*')


def _inventory(match):
    pairs = []
    for field in ("first", "second"):
        number, unit = _COUNT.fullmatch(match[field]).groups()
        role = next(k for k, pattern in _NOUNS.items() if re.fullmatch(pattern, unit, re.I))
        pairs.append((role, int(number)))
    grouped = bool(re.search(r"grouped|divided|分为|分属|分成|归为", match["join"], re.I))
    return match["name"].strip().casefold(), tuple(pairs), grouped


def _source_sentences(raw):
    start, parts = 0, []
    for stop in _STOP.finditer(raw):
        if stop[0] == "." and _ABBREVIATION.search(raw[max(start, stop.start()-12):stop.end()]):
            continue
        parts.append(raw[start:stop.end()].strip())
        start = stop.end()
    if raw[start:].strip():
        parts.append(raw[start:].strip())
    return parts


def inventory_support(statement, quotes):
    """Return a count verdict only for a complete two-role inventory assertion.

    Each quote is an independent original span. Preserve its sentence neighbors
    and physical line endings, including attribution and any explicit correction.
    """
    text = display_excerpt(statement).strip(" 。.!！")
    aside = _ASIDE.search(text) or _QUOTE_SUFFIX.search(text)
    prefix = _QUOTED_FIRST.match(text)
    if prefix and aside:
        return "unconfirmed"
    quoted_span = prefix or aside
    if prefix:
        bare = text[prefix.end():].strip()
    else:
        bare = text[:aside.start()].strip() if aside else text
    assertion = _INVENTORY.fullmatch(bare)
    if not assertion:
        return None
    name, pairs, grouped = _inventory(assertion)
    quoted = display_excerpt(quoted_span[1]).rstrip("。.").casefold() if quoted_span else ""
    # Allow a numbered, separately printed heading immediately before the
    # sentence. E.g. a PDF column can place every word of a sentence on its
    # own line. Arbitrary source prose before the subject retains its scope.
    neutral_heading = re.compile(r"^\d+(?:\.\d+)*\s*\n[ \t]*(?:functional tests? (?:in|of|for) "
                                + re.escape(assertion["name"]) + r"|dataset description|test suite)\s*\n", re.I)
    candidates = []
    for raw in quotes:
        parts = _source_sentences(raw)
        for i, segment in enumerate(parts):
            segment, heading = neutral_heading.subn("", segment, count=1)
            original = display_excerpt(segment)
            # A chunk can end just before "only if …". Require a visible
            # affirmative sentence terminator, not a question or ellipsis.
            if not original.endswith((".", "。")) or original.endswith(("..", "。。")):
                continue
            candidate = _INVENTORY.fullmatch(original[:-1].strip())
            if not candidate:
                continue
            sid, values, relation = _inventory(candidate)
            if sid != name or relation != grouped or [k for k, _ in values] != [k for k, _ in pairs]:
                continue
            before = display_excerpt(parts[i-1]) if i and not heading else ""
            after = display_excerpt(parts[i+1]) if i+1 < len(parts) else ""
            if (_SCOPED.search(before) or _ATTRIBUTED.search(before) or _SCOPED.search(after)
                    or _DEFINING_SCOPE.search(after)):
                continue
            candidates.append((values, original.rstrip("。.").casefold()))
    if not candidates or (quoted and not any(quoted == source for _, source in candidates)):
        return "unconfirmed"
    return "matched" if all(values == pairs for values, _ in candidates) else "conflict"
