"""Distinguish a caption identifier or a partition ratio from a measured score."""
from __future__ import annotations

import re
import unicodedata

from .excerpts import display_excerpt
from ..verification.text import numeric_matches


_CAPTION = re.compile(r"(?<![A-Za-z])(?P<kind>tables?|figure|fig\.?|图|表)\s*(?P<id>\d+(?:\.\d+)*(?:[a-z]|\([a-z]\))?)(?![\w]|\.\d)", re.I | re.ASCII)
_RATIO = re.compile(r"(?<![\w.])\d+(?:\.\d+)?(?:\s*[:：]\s*\d+(?:\.\d+)?)+(?![\w.%])", re.ASCII)
_SPLIT = re.compile(r"\b(?:splits?|splitting|partition(?:ing|ed)?)\b|划分|切分|分割|训练集.{0,10}测试集", re.I)
_APPROX = re.compile(r"\b(?:about|roughly|approximately|around)\b|[~≈约]", re.I)
_ROLES = re.compile(r"\b(?:train(?:ing)?|test(?:ing)?|val(?:idation)?|dev(?:elopment)?)\b|训练|测试|验证|开发", re.I)
_CONDITIONAL = re.compile(r"\b(?:if|unless|only|instead|not|never|hypothetical|previous|prior|others|"
                          r"related work|might|may|could|would|unconfirmed|without|except|assum\w*)\b|"
                          r"\bet al\.|according to|假设|先前|以往|未采用|并非|并未|没有|而非|仅当|除非", re.I)
_POSITIVE = re.compile(r"\b(?:we|our)\b.{0,90}\b(?:use|keep|split|divide|retain|follow|partition|allocate|adopt)", re.I)
# Preserve named dataset/model qualifiers, including identifiers with digits.
_NAMES = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z][A-Za-z0-9_-]+(?![A-Za-z0-9_-])", re.ASCII)
_GENERIC = {"the", "for", "on", "in", "we", "our", "a", "at", "table", "figure", "fig", "training", "test",
            "validation", "dataset", "datasets", "results", "rumor", "non-rumor", "train", "split", "reported", "using"}

_AUTHOR_YEAR = re.compile(
    r"(?<![A-Za-z0-9_-])(?P<name>[A-Z][A-Za-z0-9_-]*(?: [A-Z][A-Za-z0-9_-]*){0,3})\s*"
    r"\((?P<authors>[A-Z][A-Za-z'’., &-]{1,100}?)\s*,?\s+(?P<year>(?:19|20)\d{2}[a-z]?)\)"
)
_VERSIONED = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z][A-Za-z_-]{1,30}\d+[a-z]?(?![A-Za-z0-9_-])", re.I | re.ASCII)
_NAME_PHRASE = r"[A-Z][A-Za-z0-9_-]+(?: [A-Z][A-Za-z0-9_-]+)*"
_NAME_JOIN = r"\s*(?:[、,，]\s*(?:(?:and|与|和|及)\s*)?|和|与|及|\band\b)\s*"
_DECLARED_NAMES = re.compile(
    r"(?:使用|采用|选用|用了|包括|包含|基于|在|数据集[：:]|\b(?:used?|using|datasets include|evaluated on)\s+)"
    r"(?:了|的)?\s*(?:the\s+)?(?P<names>" + _NAME_PHRASE + r"(?:" + _NAME_JOIN + _NAME_PHRASE + r")*)")
_QUOTED_TITLE = re.compile(r'[《“"]([^》”"\n]{5,200})[》”"]')


def dataset_reference_statement(statement, quotes, cited_titles=(), other_titles=()):
    """Match dataset–author–year triples against this citation's original declaration.

    Only a matched bibliographic parenthesis is removed for subsequent quantitative
    checking. A metric, a standalone year or a split ratio retains its usual checks.
    """
    def normalize(value):
        value = unicodedata.normalize("NFKC", value)
        # A PDF can break a family name across lines, e.g. Zu-\nbiaga.
        value = re.sub(r"(?<=[A-Za-z])-\s*\n\s*(?=[a-z])", "", value)
        return " ".join(value.split())

    def triple(match):
        authors = tuple(re.findall(r"[a-z'’-]+", match["authors"].casefold()))
        return match["name"].casefold(), authors, match["year"].casefold()

    text = normalize(statement)
    observed = [normalize(q) for q in quotes]
    # Publication years used solely to cite dataset creators cannot corroborate
    # a claimed performance value, collection date, or date of this experiment.
    quantitative_quotes = [_AUTHOR_YEAR.sub(lambda m: m["name"], q) for q in observed]
    for title in _QUOTED_TITLE.findall(text):
        key = title.casefold()
        if (any(key in s.casefold() for s in other_titles)
                and not any(key in s.casefold() for s in cited_titles)):
            return statement, "wrong_source", quantitative_quotes
    # A title can itself contain a model version or a year. Its identity
    # comes from the source metadata, while dataset names come from the span.
    cited = {title.casefold() for title in cited_titles}
    text = re.sub(r"《([^》\n]+)》", lambda m: "该文" if m[1].casefold() in cited else m[0], text)
    for identifier in _VERSIONED.findall(text):
        if not any(identifier.casefold() == token.casefold()
                   for quote in observed for token in _NAMES.findall(quote)):
            return statement, "unconfirmed", quantitative_quotes
    matches = list(_AUTHOR_YEAR.finditer(text))
    available = {triple(match) for quote in observed for match in _AUTHOR_YEAR.finditer(quote)}
    if any(triple(match) not in available for match in matches):
        return statement, "unconfirmed", quantitative_quotes
    bare = _AUTHOR_YEAR.sub(lambda m: m["name"], text)
    for declaration in _DECLARED_NAMES.finditer(bare):
        for name in re.split(_NAME_JOIN, declaration["names"]):
            if not any(re.search(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", q, re.I | re.ASCII) for q in observed):
                return statement, "wrong_source", quantitative_quotes
    return bare, "matched" if matches else None, quantitative_quotes


def _names(text):
    aliases = {name for word, name in (("微博", "weibo"), ("推特", "twitter")) if word in text}
    return aliases | {t.casefold() for t in _NAMES.findall(text)
                      if any(c.isupper() or c.isdigit() for c in t) and t.casefold() not in _GENERIC}


def _roles(text):
    names = {"训练": "train", "测试": "test", "验证": "val", "开发": "dev"}
    return [names.get(v.casefold(), v.casefold()[:3])[:3] for v in _ROLES.findall(text)]


def _caption_id(match):
    return ("figure" if match["kind"].lower().startswith("fig") or match["kind"] == "图" else "table", match["id"].lower())


_PROTOCOLS = tuple(re.compile(p, re.I) for p in (
    r"random(?:ly)?|随机", r"event[- ](?:held[- ]out|based|level)|按事件|跨事件",
    r"chronological|temporal split|按时间|时间顺序", r"stratif\w*|分层",
    r"cross[- ]validation|交叉验证", r"\bbalanced\b|(?<!不)均衡|(?<!不)平衡",
    r"\b(?:imbalanced|unbalanced)\b|不均衡|不平衡",
))


def _compatible_claim(claim, source):
    if _CONDITIONAL.search(claim) or _CONDITIONAL.search(source):
        return False
    # Named qualifiers must occur as whole identifiers, not e.g. Twitter1 in Twitter16.
    observed = {token.casefold() for token in _NAMES.findall(source)} | _names(source)
    return (_names(claim) <= observed and
            all(not p.search(claim) or p.search(source) for p in _PROTOCOLS))


def reference_value_support(statement, quotes):
    """A narrowly matched reference is a numerical check, never full semantic approval."""
    text = unicodedata.normalize("NFKC", statement)
    ratio, caption = _RATIO.search(text), _CAPTION.search(text)
    if not ratio and not caption:
        return None
    # Leave actual measurements to the existing protocol/metric checker. In
    # particular a table number cannot stand in for the value in a result.
    target = ratio or caption
    if numeric_matches(text[:target.start()] + " " + text[target.end():]):
        return None
    if ratio:
        if not _SPLIT.search(text):
            return None
        expected = re.sub(r"\s+", "", ratio[0])
        observed = set()
        for quote in quotes:
            clean = display_excerpt(unicodedata.normalize("NFKC", quote))
            for part in re.split(r"(?<=[.!?。！？])\s+(?=[A-Z\u3400-\u9fff])|[;；]", clean):
                ratios = list(_RATIO.finditer(part))
                if len(ratios) != 1 or not _SPLIT.search(part) or not _POSITIVE.search(part):
                    continue
                if (_CONDITIONAL.search(clean) or not _compatible_claim(text, part)
                        or (_APPROX.search(part) and not _APPROX.search(text))):
                    continue
                if _roles(text) and _roles(text) != _roles(part):
                    continue
                if not _names(text):
                    continue
                observed.add(re.sub(r"\s+", "", ratios[0][0]))
        return "matched" if observed == {expected} else "unconfirmed"

    # Accept a caption-only result reference against the cited caption and
    # its subpanels. Unrelated prose or another table cannot supply its scope.
    if not re.search(r"results?|结果", text, re.I):
        return None
    if (not _names(text) or re.search(r"优于|显著|提高|提升|退化|导致|证明|因果|"
                                      r"\b(?:better|worse|improv\w*|outperform\w*|prove\w*|significant\w*)\b", text, re.I)):
        return "unconfirmed"
    for quote in quotes:
        start = _CAPTION.match(quote.strip())
        if not start or _caption_id(start) != _caption_id(caption):
            continue
        tail = quote.strip()[start.end():]
        if not re.match(r"^\s*[:.：]", tail):
            continue
        body = _CAPTION.split(tail, maxsplit=1)[0]
        if re.search(r"results?|结果", body, re.I) and _compatible_claim(text, body):
            return "matched"
    return "unconfirmed"
