"""Source-scoped abbreviation definitions for Wiki identity decisions.

Only the compiler's validated document or a freshly hash-checked original can
supply a definition. Entity titles propose spellings to look for, never proof.
"""
from __future__ import annotations

import re
import sqlite3
import unicodedata
from collections import defaultdict
from functools import lru_cache

from ..extraction.document_knowledge import _REFERENCE, _body_span
from ..parsing.registry import document_parser_identity
from .attribution import _named_role


_SHORT = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*\Z")
_PAREN = re.compile(r"([^()（）]+?)\s*[(（]\s*([^()（）]+?)\s*[)）]\Z")
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]*")
_DASH = str.maketrans({ch: "-" for ch in "‐‑‒–—−"})
_CONNECTORS = {"of", "for", "from", "in", "to", "and", "the", "with", "a", "an", "on", "via", "by", "as"}
_QUALIFIER = (
    r"(?:multi[- ]?lingual|cross[- ]?lingual|monolingual|bilingual|extended|augmented|filtered|revised"
    r"|base|large|small|tiny|mini|xl|train(?:ing)?|test|validation|subset|split|v(?:ersion)?\.?\s*\d+(?:\.\d+)*)"
)
_QUALIFIED_PREFIX = re.compile(r"\b" + _QUALIFIER + r"\s+$", re.I)
_QUALIFIED_SUFFIX = re.compile(r"^\s+(?:v(?:ersion)?\.?\s*\d+(?:\.\d+)*|(?:training|test|validation) (?:subset|split))\b", re.I)
_NON_DEFINITION = re.compile(r"(?:\b(?:incorrectly (?:expanded as|called)|does not stand for"
                             r"|is not (?:an abbreviation for|short for)|hypothetical)\s+|误称为\s*)$", re.I)
_RESERVED = {"train", "test", "dev", "val", "small", "large", "base", "tiny", "mini", "full"}


def _key(value):
    return " ".join(unicodedata.normalize("NFKC", value).translate(_DASH).casefold().replace("-", " ").split())


def _short(value):
    return (2 <= len(value) <= 12 and _SHORT.fullmatch(value)
            and sum(ch.isupper() for ch in value) >= 2 and value.casefold() not in _RESERVED
            and not re.fullmatch(r"[vV]\d+.*", value))


def _aligned_start(text, short):
    """Align short letters backwards and require the first at a word boundary."""
    position = len(text)
    letters = short.replace("-", "").casefold()
    lower = text.lower()
    for index in range(len(letters) - 1, -1, -1):
        while True:
            position = lower.rfind(letters[index], 0, position)
            if position < 0:
                return None
            if index or position == 0 or not lower[position - 1].isalnum():
                break
    return position


def _long(value):
    return (2 <= len(_WORD.findall(value)) <= 12 and len(value) <= 160
            and re.fullmatch(r"[A-Za-z][A-Za-z0-9\s\-‐‑‒–—−]*", value))


def _can_expand(long, short):
    # Full content-word initials must occur in order. Interior letters (e.g.
    # the C in HateCheck) are allowed, but "BERT" cannot expand to a long
    # string just because its letters occur somewhere in the first two words.
    letters = iter(short.replace("-", "").casefold())
    initials = [word[0].casefold() for word in _WORD.findall(long) if word.casefold() not in _CONNECTORS]
    return (len(initials) >= 2 and all(ch in letters for ch in initials)
            and _aligned_start(long, short) == 0)


@lru_cache(maxsize=8192)
def _forms(name):
    value = unicodedata.normalize("NFKC", name).strip().translate(_DASH)
    combined = _PAREN.fullmatch(value)
    if combined:
        for long, short in (combined.groups(), tuple(reversed(combined.groups()))):
            if _short(short) and _long(long) and _can_expand(long, short):
                return short, long
        return "", ""
    if _short(value):
        return value, ""
    if value.islower() and 2 <= len(value) <= 10 and _SHORT.fullmatch(value) and value not in _RESERVED:
        return value.upper(), ""
    return ("", value) if _long(value) else ("", "")


def _hypotheses(left, right):
    first, second = _forms(left["name"]), _forms(right["name"])
    for (short, defined), (other_short, other_long) in ((first, second), (second, first)):
        if not short or not other_long or other_short and short.casefold() != other_short.casefold():
            continue
        if defined and _key(defined) != _key(other_long):
            continue
        if _can_expand(other_long, short):
            yield short, other_long


def _rival_titles(left, right):
    a_short, a_long = _forms(left["name"])
    b_short, b_long = _forms(right["name"])
    if a_short and a_long and b_long and a_short.casefold() == b_short.casefold() and _key(a_long) != _key(b_long):
        return _key(b_long)
    return ""


def might_define(left, right):
    """Cheap name-only prefilter without reading a source or generating an alias."""
    return left["type"] == right["type"] and bool(_rival_titles(left, right) or next(_hypotheses(left, right), None))


def _definition_spans(text, short):
    dash = r"[-‐‑‒–—−]"
    form = dash.join(re.escape(s) for s in short.split("-"))
    marker = re.compile(r"[（(]\s*(?P<short>" + form + r")\s*[)）]", re.I)
    # Keep the search within a single phrase. Word count and length bounds
    # prevent finding an arbitrary phrase elsewhere on the page.
    word = r"[A-Za-z][A-Za-z0-9]*(?:[-‐‑‒–—−][A-Za-z0-9]+)*"
    words = min(12, len(short) + 5)
    prefix = re.compile(r"(?:" + word + r"\s+){0," + str(words - 1) + "}" + word + r"\s*\Z")
    for match in marker.finditer(text):
        if not _short(match["short"].translate(_DASH)):
            continue
        fragment = text[max(0, match.start() - 180):match.start()]
        before = prefix.search(fragment)
        if not before:
            continue
        segment = before[0].rstrip()
        aligned = _aligned_start(segment, short)
        if (aligned is not None and _long(segment[aligned:]) and _can_expand(segment[aligned:], short)):
            start = match.start() - len(fragment) + before.start() + aligned
            yield start, match.end(), segment[aligned:], match["short"]
    reverse = re.compile(r"(?<![\w+#-])(?P<short>" + form + r")\s*[(（]\s*(?P<long>" + word
                         + r"(?:\s+" + word + r"){0,11})\s*[)）]", re.I)
    for match in reverse.finditer(text):
        if (_short(match["short"].translate(_DASH)) and _long(match["long"])
                and _can_expand(match["long"], short)):
            yield match.start(), match.end(), match["long"], match["short"]


def _roles(text, start, end):
    # Normalize whitespace before applying the shared mention-role grammar.
    left, phrase, right = (" ".join(s.lower().split()) for s in
                           (text[max(0, start - 160):start], text[start:end], text[end:end + 180]))
    left += " " if start and text[start - 1].isspace() else ""
    right = (" " if end < len(text) and text[end].isspace() else "") + right
    sample = left + phrase + right
    return _named_role(sample, re.compile(re.escape(phrase)).match(sample, len(left)))


class IdentityProofIndex:
    """A request-local cache; a given original is parsed at most once per index."""

    def __init__(self, config, entities):
        self._initialize(entities)
        self._config = config
        self._records = None

    def _initialize(self, entities):
        self._documents = {}
        self._titles = {}
        self._occurrences = {}
        self._name_roles = defaultdict(set)
        self._definition_sources = defaultdict(set)
        for entity in entities:
            short, long = _forms(entity["name"])
            names = {_key(n) for n in (short, long) if n}
            if short and long:
                self._definition_sources[entity["type"], short.casefold()].update(entity["sources"])
            for definition in entity.get("definitions", ()):
                self._definition_sources[entity["type"], definition["short"].casefold()].add(definition["source_id"])
            for sid in entity["sources"]:
                for name in names:
                    self._name_roles[sid, name].add(entity["type"])

    @classmethod
    def from_sources(cls, sources, entities):
        """The compiler already checked each original's hash and parser identity."""
        index = cls.__new__(cls)
        index._initialize(entities)
        index._config = None
        for source in sources:
            index._documents[source.source_id] = source.document
            index._titles[source.source_id] = source.paper.title
            for definition in getattr(source, "entity_aliases", ()):
                index._definition_sources[definition["kind"], definition["short"].casefold()].add(source.source_id)
        return index

    def _document(self, sid):
        if sid in self._documents or self._config is None:
            return self._documents.get(sid)
        from .entity_candidates import _readonly, _validated_document
        if self._records is None:
            self._records = {}
            conn = _readonly(self._config)
            if conn:
                try:
                    for row in conn.execute("SELECT s.*,p.title AS paper_title FROM sources s "
                                            "LEFT JOIN papers p ON p.id=s.id WHERE s.deleted_at IS NULL"):
                        self._records[row["id"]] = dict(row)
                        self._titles[row["id"]] = row["paper_title"] or row["original_name"]
                except sqlite3.Error:
                    self._records.clear()
                finally:
                    conn.close()
        record = self._records.get(sid)
        self._documents[sid] = _validated_document(self._config, record) if record else None
        return self._documents[sid]

    def _definitions(self, sid, short):
        key = sid, short.casefold()
        if key in self._occurrences:
            return self._occurrences[key]
        hits = []
        document = self._document(sid)
        if document is not None:
            identity = document_parser_identity(document)
            for page in document.pages:
                text = page.text
                boundary = next((line.start() for line in re.finditer(r"(?m)^[^\n]+$", text)
                                 if _REFERENCE.fullmatch(line[0])), len(text))
                for start, end, long, spelling in _definition_spans(text[:boundary], short):
                    before = text[max(0, start - 100):start]
                    if (_QUALIFIED_PREFIX.search(before) or _QUALIFIED_SUFFIX.match(text[end:end + 50])
                            or _NON_DEFINITION.search(before) or not _body_span(document, page.number, start, end)):
                        continue
                    quote = text[start:end]
                    hits.append((_key(long), _roles(text, start, end), {
                        "short": spelling, "long": long, "source_id": sid, "source_hash": sid,
                        "source_title": self._titles.get(sid, ""), "page": page.number, "page_number": page.number,
                        "char_start": start, "char_end": end, "quote": quote, "text": quote,
                        "locator": f"page:{page.number}#chars={start}-{end}", **identity,
                    }))
                if boundary != len(text):
                    break
        self._occurrences[key] = hits
        return hits

    def compare(self, left, right):
        result = {"status": "none", "reason": "", "evidence": [], "covered_sources": [], "unresolved_sources": []}
        if left["type"] != right["type"]:
            return result
        rival = _rival_titles(left, right)
        hypothesis = _forms(left["name"]) if rival else next(_hypotheses(left, right), None)
        if not hypothesis:
            return result
        short, long = hypothesis
        kind, expected = left["type"], _key(long)
        short_sources = set()
        for entity in (left, right):
            if not _forms(entity["name"])[1]:
                short_sources.update(entity["sources"])
        shared = set(left["sources"]) & set(right["sources"])
        considered = set(left["sources"]) | set(right["sources"]) if rival else short_sources | shared
        hits, conflicts = {}, {}
        foreign_role = False
        other_definitions = self._definition_sources.get((kind, short.casefold()), set())
        for sid in sorted(considered | other_definitions):
            definitions = self._definitions(sid, short)
            attested_roles = defaultdict(set)
            for expanded, roles, _ in definitions:
                attested_roles[expanded].update(roles)
            for expanded, roles, evidence in definitions:
                possible = self._name_roles.get((sid, _key(short)), set()) | self._name_roles.get((sid, expanded), set())
                if roles and roles != {kind}:
                    foreign_role |= expanded == expected
                    continue
                if not roles and (len(possible) > 1 or attested_roles[expanded] - {kind}):
                    continue
                if expanded == expected:
                    if sid in considered:
                        hits.setdefault(sid, evidence)
                else:
                    conflicts.setdefault((sid, expanded), evidence)
        result["covered_sources"] = sorted(hits)
        result["unresolved_sources"] = sorted(considered - hits.keys())
        if rival and not (set(hits) & set(left["sources"]) and
                          any(sid in right["sources"] and expanded == rival for sid, expanded in conflicts)):
            return result
        if conflicts:
            result.update(status="ambiguous", reason="论文把该简称用于另一全称，需要分开核对指代。",
                          evidence=[*hits.values(), *conflicts.values()])
        elif shared & hits.keys():
            result.update(status="verified", reason="在共同来源的正文定位到完整的全称和简称。",
                          evidence=list(hits.values()))
        elif foreign_role:
            result["reason"] = "原文中该全称和简称对应另一种实体类型。"
        return result
