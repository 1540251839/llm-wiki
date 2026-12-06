"""Conservative document-level entity identity and read-only gap diagnosis.

Keep original mentions, claims, and field anchors unchanged. A source-explicit
abbreviation can share one Wiki/graph identity *within that paper*. It never
becomes a global alias, and neither a model nor an acronym heuristic alone
can assert identity. Unsupported fields are reported, not fabricated.
"""
from __future__ import annotations

import re
from collections import defaultdict

from ..models import Page, claim_relation_key
from ..parsing.registry import document_parser_identity

VERSION = "paper-entity-resolution-1"
META_KEY = "document_entity_resolution"
KINDS = ("method", "dataset", "topic")
_MAX_NAMES = 160
_MAX_PAIRS = 96
_MAX_ALIASES = 32
_SHORT = re.compile(r"(?:[A-Z]{2,10}(?:-[A-Z]{1,8})*|[A-Z][a-z]{1,3}-[A-Z]{2,8})\Z")
_LONG = re.compile(r"[A-Za-z]+(?:[-–][A-Za-z]+)*(?:\s+[A-Za-z]+(?:[-–][A-Za-z]+)*){1,11}\Z")
_COMBINED = re.compile(r"(.+?)\s*[（(]\s*([^()（）]+?)\s*[)）]\Z")
_REFERENCE = re.compile(r"^\s*(?:(?:\d+\.?\s+)?(?:references|bibliography)|参考文献)\s*$", re.I)


def name_key(value):
    return " ".join(str(value).split()).casefold()


def _compatible(long, short):
    if not _SHORT.fullmatch(short) or not _LONG.fullmatch(long) or len(long) > 150:
        return False
    words = long.split()
    initials = "".join(w[0].upper() for w in words)
    split_initials = "".join(w[0].upper() for w in re.split(r"[-–\s]+", long))
    if short.replace("-", "").isupper():
        return short.replace("-", "") in {initials, split_initials}
    prefix, sep, rest = short.partition("-")
    return bool(sep and words[0].casefold().startswith(prefix.casefold())
                and "".join(w[0].upper() for w in words[1:]) == rest)


# Only the final architectural noun can change grammatical number. The rest
# (modifiers, scientific spelling and qualifiers) must be identical.
_METHOD_HEADS = {"network", "model", "encoder", "decoder", "classifier", "algorithm", "architecture"}


def _method_number_key(name):
    if not _LONG.fullmatch(name):
        return ""
    prefix, _, head = name_key(name).rpartition(" ")
    if head.endswith("s"):
        head = head[:-1]
    return prefix + " " + head if prefix and head in _METHOD_HEADS else ""


def _number_spellings(names, long, short):
    family = _method_number_key(long)
    if not family:
        return []
    variants = []
    for name in names:
        match = _COMBINED.fullmatch(name)
        spelling = match[1] if match else name
        if _method_number_key(spelling) != family:
            continue
        if match and match[2] != short and _SHORT.fullmatch(match[2]):
            return []  # A competing short name requires a governance decision.
        if name_key(spelling) != name_key(long) and (not match or match[2] == short):
            variants.append(name)
    return variants


def _typed_names(paper):
    values = {kind: {} for kind in KINDS}
    def add(kind, name):
        if kind not in values or not isinstance(name, str) or not name.strip() or len(name) > 180:
            return
        name = " ".join(name.split())
        if len(values[kind]) >= _MAX_NAMES:
            return
        values[kind].setdefault(name_key(name), name)
        match = _COMBINED.fullmatch(name)
        if match and _compatible(*match.groups()):
            for part in match.groups():
                values[kind].setdefault(name_key(part), part)
    for kind, mentions in (("method", paper.methods), ("dataset", paper.datasets), ("topic", paper.topics)):
        for mention in mentions:
            add(kind, mention if isinstance(mention, str) else mention.name)
    for claim in paper.claims:
        for mention in claim.get("entities") or ():
            if isinstance(mention, dict):
                add(mention.get("type"), mention.get("name"))
    return values


def _body_span(document, page, start, end):
    # Never learn document aliases solely from the reference list or a table.
    for block in document.blocks:
        if block.page == page and start < block.char_end and end > block.char_start:
            if block.block_type == "table" or _REFERENCE.fullmatch(str(block.section or "")):
                return False
    return True


def _definition(document, long, short):
    text_pattern = r"\s+".join(re.escape(word) for word in long.split())
    pattern = re.compile(r"(?<![\w+#-])(?i:" + text_pattern + r")\s*[（(]\s*"
                         + re.escape(short) + r"\s*[)）](?![\w+#-])")
    for page in document.pages or [Page(1, document.text)]:
        # The parser may have no structural blocks on a legacy source. Stop
        # at a standalone references heading even on the same page.
        boundary = next((m.start() for m in re.finditer(r"(?m)^\s*[^\n]+$", page.text)
                         if _REFERENCE.fullmatch(m.group(0))), len(page.text))
        for match in pattern.finditer(page.text, 0, boundary):
            if _body_span(document, page.number, match.start(), match.end()):
                return {"page": page.number, "char_start": match.start(), "char_end": match.end(),
                        "quote": match.group(0), **document_parser_identity(document)}
        if boundary < len(page.text):
            break
    return None


def _competing_expansion(document, short, long):
    """A second written definition can veto a number variant even when extraction omitted it."""
    mark = re.compile(r"[（(]\s*" + re.escape(short) + r"\s*[)）]")
    prefix = re.compile(r"(?<![A-Za-z-])(?:[A-Za-z]+(?:[-–][A-Za-z]+)*\s+){1,11}"
                        r"[A-Za-z]+(?:[-–][A-Za-z]+)*\s*$")
    family = _method_number_key(long)
    for page in document.pages or [Page(1, document.text)]:
        boundary = next((m.start() for m in re.finditer(r"(?m)^\s*[^\n]+$", page.text)
                         if _REFERENCE.fullmatch(m.group(0))), len(page.text))
        for occurrence in mark.finditer(page.text, 0, boundary):
            before = page.text[max(0, occurrence.start()-190):occurrence.start()]
            candidates = prefix.search(before)
            if not candidates or not _body_span(document, page.number, occurrence.start(), occurrence.end()):
                continue
            words = candidates.group().split()
            for i in range(len(words) - 1):
                name = " ".join(words[i:])
                if _compatible(name, short) and _method_number_key(name) != family:
                    return True
        if boundary != len(page.text):
            break
    return False


def find_document_aliases(paper, document):
    """Only unambiguous, same-type explicit long-form (short-form) definitions.

    Names must already be candidates in the extraction. No fuzzy matching,
    pronoun resolution, numeric variants, or semantic synonyms. A competing
    named expansion for an abbreviation blocks automatic local grouping.
    """
    if paper.extraction_mode == "basic":
        return []
    names = _typed_names(paper)
    candidates = defaultdict(list)
    pair_count = 0
    for kind in KINDS:
        short_names = sorted(n for n in names[kind].values() if _SHORT.fullmatch(n))
        long_names = sorted(n for n in names[kind].values() if _LONG.fullmatch(n))
        for short in short_names:
            for long in long_names:
                if not _compatible(long, short):
                    continue
                pair_count += 1
                if pair_count > _MAX_PAIRS:
                    # A bounded diagnostic must not choose an arbitrary subset
                    # when it cannot finish the ambiguity check.
                    return []
                evidence = _definition(document, long, short)
                if evidence:
                    candidates[kind, name_key(short)].append({
                        "kind": kind, "short": short, "long": long, "evidence": evidence,
                    })
    result = []
    for (kind, _), items in sorted(candidates.items()):
        families = {_method_number_key(item["long"]) for item in items}
        if len(items) > 1 and (kind != "method" or "" in families or len(families) != 1):
            continue
        primary = min(items, key=lambda item: (item["evidence"]["page"], item["evidence"]["char_start"]))
        variants = _number_spellings(names[kind].values(), primary["long"], primary["short"]) if kind == "method" else []
        if variants:
            if _competing_expansion(document, primary["short"], primary["long"]):
                continue
            primary["number_spellings"] = variants
        result.append(primary)
    return result if len(result) <= _MAX_ALIASES else []


def record_document_aliases(paper, document):
    rows = find_document_aliases(paper, document)
    if rows:
        paper.extraction_meta[META_KEY] = {"version": VERSION, "aliases": rows}
    else:
        paper.extraction_meta.pop(META_KEY, None)
    return rows


def validated_document_aliases(paper, document):
    """Reproduce the exact parser-owned definitions, never trust cached offsets."""
    payload = paper.extraction_meta.get(META_KEY)
    if not isinstance(payload, dict) or payload.get("version") != VERSION:
        return ()
    saved = payload.get("aliases")
    if not isinstance(saved, list) or not saved or len(saved) > _MAX_ALIASES:
        return ()
    # Older snapshots store only the definition. Reproduce that exact proof
    # first, then derive any new inflections from this paper's typed names.
    # Never use number spellings supplied by the saved payload as evidence.
    def definition(row):
        return {key: row.get(key) for key in ("kind", "long", "short", "evidence")}
    proofs = [definition(row) for row in saved if isinstance(row, dict)]
    return tuple(row for row in find_document_aliases(paper, document) if definition(row) in proofs)


def resolve_paper_entity(registry, aliases, kind, name):
    """Resolve a local alias to a canonical long name without global registration.

    Explicit global policy wins. Local spellings are returned separately and
    must never be written as global aliases into the compiler manifest.
    """
    key = name_key(name)
    for row in aliases:
        if row["kind"] != kind:
            continue
        short, long = row["short"], row["long"]
        local = [short, long, long + " (" + short + ")", long + "（" + short + "）"]
        inflections = row.get("number_spellings", ())
        if key not in {name_key(v) for v in (*local, *inflections)}:
            continue
        target = registry.resolve(kind, long)
        # Registry checks known/default aliases and explicit administrative
        # decisions without registering the short spelling as a new entity.
        if not all(registry.permits_document_alias(kind, v, target["canonical_id"]) for v in local):
            break
        if all(registry.permits_document_alias(kind, v, target["canonical_id"]) for v in inflections):
            local.extend(inflections)
        if key in {name_key(v) for v in local}:
            return {**target, "local_aliases": local}
    return registry.resolve(kind, name)


def page_entity_spellings(spec, source_id, aliases=(), registry=None):
    """Spellings of one page in ONE contributing original.

    Local aliases have already been reproduced from parser-owned spans. They
    remain source-scoped, respect the current global governance policy, and
    are never appended to the global page alias list. Compilers may carry a
    transient source_spellings map to downstream readers.
    """
    names = [spec["title"], *spec.get("aliases", ())]
    if spec["type"] not in KINDS:
        return tuple(dict.fromkeys(names))
    if registry is not None:
        for row in aliases:
            if row["kind"] != spec["type"]:
                continue
            target = resolve_paper_entity(registry, aliases, row["kind"], row["long"])
            if target["canonical_id"] == spec["id"]:
                names.extend(target.get("local_aliases", ()))
    else:
        names.extend(spec.get("source_spellings", {}).get(source_id, ()))
    return tuple(dict.fromkeys(names))


def knowledge_diagnostics(paper, bundle=None):
    """Field/claim coverage, not scientific completeness or factual truth."""
    from ..verification.claims import content_digest, factual_extraction_payload, is_current_support

    base = {"mode": paper.extraction_mode, "items": [],
            "alias_candidates": (paper.extraction_meta.get(META_KEY) or {}).get("aliases", [])
            if isinstance(paper.extraction_meta.get(META_KEY), dict) else []}
    if paper.extraction_mode == "basic":
        return base
    bundle = bundle or {}
    current = (bundle.get("source_id") == paper.source_hash and
               bundle.get("extraction_digest") == content_digest(factual_extraction_payload(paper)))
    registered = [c for c in bundle.get("claims", []) if isinstance(c, dict) and is_current_support(c)] if current else []
    candidates = [c for c in paper.claims if isinstance(c, dict)]
    def nonempty(value):
        return bool(value and (not isinstance(value, str) or value.strip()))
    def add(key, label, focus, fields, match, hint):
        found = sum(bool(match(c)) for c in candidates)
        checked = sum(bool(match(c)) for c in registered)
        populated = all(nonempty(v) for v in fields)
        state = "recorded" if populated and checked else "pending" if populated or found or checked else "unrecorded"
        base["items"].append({"key": key, "label": label, "focus": focus,
                              "state": state, "candidate_count": found, "supported_count": checked,
                              "hint": hint})
    add("overview", "研究问题与主题", "overview", (paper.research_problem, paper.topics),
        lambda c: c.get("claim_type") in {"research_problem", "abstract", "topic"},
        "如原文有明确研究问题或任务，可补充研究概览。")
    add("method", "核心方法与机制", "method", (paper.methods, paper.methodology),
        lambda c: c.get("claim_type") in {"method", "method_usage", "contribution"},
        "如方法章节已有明确技术机制，可补充方法。")
    method_count = len({name_key(m.name) for m in paper.methods if m.name.strip()})
    if method_count > 1:
        def named_relation(c):
            key = claim_relation_key(c.get("attributes"))
            return bool(key and key[1] != "SUBTOPIC_OF")
        add("method_relations", "明确的方法关系", "method", (any(named_relation(c) for c in candidates),),
            named_relation, "多方法并不必然存在组成、改进或变体关系；仅在原文明确给出时补充。")
    add("experiment", "实验设置与结果", "experiment", (paper.experiment_info, paper.datasets, paper.metrics),
        lambda c: c.get("claim_type") in {"experiment_result", "finding", "dataset_usage", "result"},
        "理论或综述论文可能没有实验；如有明确实验设置，可补充实验。")
    add("limitations", "研究局限", "", (paper.limitations,),
        lambda c: c.get("claim_type") == "limitation",
        "缺少局限记录不代表论文有缺陷；如需要，可在完整深读中核对。")
    return base
