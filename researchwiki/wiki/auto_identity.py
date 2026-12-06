"""Type-local rules for automatically consolidating Wiki entity spellings."""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

_DASHES = str.maketrans({char: "-" for char in "‐‑‒–—−"})
_SHORT = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*")
_COMBINED = re.compile(r"([^()]+?)\s*\(\s*([^()]+?)\s*\)")
_INLINE = re.compile(r"([^()]+?)\s*\(\s*([^()]+?)\s*\)([^()]*)")
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_CJK_GAP = re.compile(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])")
_COMPOUNDS = re.compile(r"\b(data sets?|multi modal|cross lingual|pre trained|semi supervised)\b")
_NUMBERS = re.compile(r"\d+(?:\.\d+)*")
_SCOPE_CODES = frozenset("EN ES DE FR ZH AR IT RU PT JA KO NL CN DEV TEST TRAIN OOD XL".split())
_PLURALS = {
    "algorithms": "algorithm", "approaches": "approach", "architectures": "architecture",
    "attacks": "attack", "behaviors": "behavior", "benchmarks": "benchmark",
    "classifiers": "classifier", "datasets": "dataset", "decoders": "decoder",
    "encoders": "encoder", "methods": "method", "models": "model", "networks": "network",
    "tasks": "task", "techniques": "technique", "transformers": "transformer",
}
_SPELLINGS = {
    "behaviour": "behavior", "behaviours": "behaviors", "labelling": "labeling",
    "modelling": "modeling", "normalisation": "normalization", "optimisation": "optimization",
    "recognised": "recognized", "rumour": "rumor", "rumours": "rumors",
}
# In topic names these nouns often modify a task ("toxic meme detection").
# An individual dataset called Tweets need not equal a dataset called Tweet.
_TOPIC_NOUNS = {
    "documents": "document", "images": "image", "labels": "label", "memes": "meme",
    "messages": "message", "posts": "post", "rumors": "rumor", "tweets": "tweet",
}
# A spelling correction must have an academic word as its target. Never trim a
# letter indiscriminately from a proper name, e.g. two named model variants.
_TYPO_TARGETS = frozenset("""
    adaptation architecture attention benchmark classification convolutional detection
    embedding evaluation experiment extraction learning mechanism multilingual network
    optimization propagation recognition recurrent representation retrieval supervised transformer
""".split())


@lru_cache(maxsize=4096)
def _name(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).translate(_DASHES)
    return " ".join("".join(ch for ch in normalized if unicodedata.category(ch) != "Cf").split())


def _is_short(name: str) -> bool:
    return (2 <= len(name) <= 15 and _SHORT.fullmatch(name) is not None
            and sum(ch.isupper() for ch in name) >= 2)


def _expansion(long: str, short: str) -> bool:
    if not _is_short(short) or short.upper() in _SCOPE_CODES:
        return False
    word_groups = [
        re.findall(r"[A-Za-z]+(?:-[A-Za-z]+)*", long),
        re.findall(r"[A-Za-z]+", _CAMEL.sub(" ", long)),
    ]
    short_key = short.replace("-", "").casefold()
    upper_initials = "".join(char.casefold() for char in short if char.isupper())
    spellings = {short_key, upper_initials}
    if short.endswith("s"):
        spellings.add(short_key[:-1])
    for words in word_groups:
        # A modifier may precede the term being abbreviated. Only strip a
        # parenthesis in this case; retain every word of the name itself.
        initials = "".join(word[0] for word in words).casefold()
        for spelling in spellings:
            if len(spelling) >= 2 and initials.endswith(spelling):
                return True
    return False


@lru_cache(maxsize=4096)
def _parts(name: str) -> tuple[str, str]:
    match = _INLINE.fullmatch(name)
    if match:
        long, short, suffix = match.groups()
        if _expansion(long, short):
            return " ".join((long + " " + suffix).split()), short
        if _expansion(short, long):
            return " ".join((short + " " + suffix).split()), long
    return name, ""


@lru_cache(maxsize=4096)
def _words(name: str) -> tuple[str, ...]:
    normalized = _CAMEL.sub(" ", name).casefold()
    normalized = re.sub(r"(?<=\w)[_-](?=\w)", " ", normalized)
    normalized = _CJK_GAP.sub("", normalized)
    normalized = _COMPOUNDS.sub(lambda match: match.group().replace(" ", ""), normalized)
    return tuple(normalized.split())


def _canonical_words(kind: str, words: tuple[str, ...]) -> tuple[str, ...]:
    normalized = [_SPELLINGS.get(word, word) for word in words]
    if kind == "topic" and len(words) >= 2:
        normalized = [_TOPIC_NOUNS.get(word, word) for word in normalized]
    if normalized:
        normalized[-1] = _PLURALS.get(normalized[-1], normalized[-1])
    return tuple(normalized)


@lru_cache(maxsize=4096)
def auto_identity_blocks(name: str) -> tuple[str, ...]:
    """Blocking keys with recall for spelling rules and source-defined acronyms."""
    label = _name(name)
    if not label:
        return ()
    stem, _ = _parts(label)
    words = _words(stem)
    if not words:
        return ()
    # Typos may transpose the first two letters. The last word must still
    # match if the first word differs. Distinct namespaces avoid collisions.
    return ("initial:" + label[0].casefold(), "last:" + _canonical_words("topic", words)[-1])


def _typo(first: str, second: str) -> bool:
    if (min(len(first), len(second)) < 7 or not first.isascii() or not second.isascii()
            or not first.isalpha() or not second.isalpha()
            or (first in _TYPO_TARGETS) == (second in _TYPO_TARGETS)):
        return False
    if abs(len(first) - len(second)) == 1:
        shorter, longer = sorted((first, second), key=len)
        return any(longer[:i] + longer[i + 1:] == shorter for i in range(1, len(longer) - 1))
    if len(first) != len(second):
        return False
    diff = [i for i, (a, b) in enumerate(zip(first, second)) if a != b]
    return (len(diff) == 2 and diff[1] == diff[0] + 1
            and first[diff[0]] == second[diff[1]] and first[diff[1]] == second[diff[0]])


def _proved_short_form(short: str, name: str) -> bool:
    """A validated short name can expand into a name with a *different* scope word.

    MHC can name a multilingual corpus when the paper says so. The corpus
    named inside that expansion (HateCheck) is still a separate dataset.
    """
    if not _is_short(short) and not (short.islower() and _is_short(short.upper())):
        return False
    match = _COMBINED.fullmatch(name)
    if match:
        long, displayed = match.groups()
        if short.casefold() == long.casefold():
            long = displayed
        elif short.casefold() != displayed.casefold():
            return False
    else:
        long = name
    parts = re.findall(r"[\w]+", long.casefold())
    short_parts = short.casefold().split("-")
    return (short[0].casefold() == long[0].casefold() and len(_words(long)) >= 2 and not _is_short(long)
            and short.casefold() not in parts
            and not (len(short_parts) > 1 and short_parts[0] in parts))


def auto_identity_reason(kind: str, left_name: str, right_name: str, *, explicit_alias: bool = False) -> str:
    """Return an automatic merge reason, or the empty string for an uncertain pair.

    The caller supplies two names of the same kind. Set explicit_alias only
    for an unambiguous definition verified against a typed source passage.
    """
    if kind not in {"dataset", "method", "topic"}:
        return ""
    left, right = _name(left_name), _name(right_name)
    if not left or not right or not any(ch.isalnum() for ch in left + right):
        return ""
    if left.casefold() == right.casefold():
        return "名称仅有大小写、全半角或排版差异"
    # A decimal version vs a differently punctuated release, or an extra
    # numerical identifier, stays separate even when word boundaries match.
    if _NUMBERS.findall(left) != _NUMBERS.findall(right):
        return ""
    left_base, left_short = _parts(left)
    right_base, right_short = _parts(right)
    if left_short and right_short and left_short.casefold() != right_short.casefold():
        return ""
    if left_base.casefold() == right_base.casefold():
        return "相同全称附有缩写"
    a, b = _words(left_base), _words(right_base)
    if a == b:
        return "名称仅有分词或连字符差异"
    if _canonical_words(kind, a) == _canonical_words(kind, b):
        return "名称仅有规范单复数或英美拼写差异"
    if explicit_alias and (_proved_short_form(left, right) or _proved_short_form(right, left)):
        return "同类型实体的全称与简称有原文定义"
    if len(a) == len(b) and len(a) >= 2 and any(x == y and len(x) >= 4 for x, y in zip(a, b)):
        differences = [(x, y) for x, y in zip(a, b) if x != y]
        if len(differences) == 1 and _typo(*differences[0]):
            return "同一多词名称仅有一个常用学术词的轻微拼写差异"
    return ""
