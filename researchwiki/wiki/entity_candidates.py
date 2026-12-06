"""Offline discovery of possible entity duplicates; never an identity verdict.

Only entities in both the active compiler manifest and the current SQLite
index are considered. Scores rank review candidates, not probabilities that
two objects are identical. All source excerpts are revalidated against the
immutable original, and keyword locations never become supported claims.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
from difflib import SequenceMatcher
from itertools import combinations
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..verification.claims import is_current_support
from ..config import Config
from ..models import StructuredPaper
from ..extraction.document_knowledge import META_KEY, page_entity_spellings, validated_document_aliases
from .entities import load_entity_registry
from ..parsing.pdf import parse_file
from ..parsing.registry import document_parser_identity, parse_for_paper
from .manager import parse_frontmatter


ENTITY_TYPES = {"method", "dataset", "topic"}
_HASH = re.compile(r"^[0-9a-f]{64}$")
_GENERIC = {"the", "a", "an", "of", "and", "for", "in", "on", "with", "to",
            "method", "approach", "dataset", "benchmark", "attack", "technique", "based"}
_PLURALS = {"attacks": "attack", "models": "model", "datasets": "dataset",
            "methods": "method", "behaviors": "behavior", "behaviours": "behavior",
            "behaviour": "behavior", "benchmarks": "benchmark", "techniques": "technique",
            "approaches": "approach", "tasks": "task", "networks": "network",
            "algorithms": "algorithm"}
_DASHES = str.maketrans({char: "-" for char in "‐‑‒–—−"})


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":")).encode()).hexdigest()


def formatting_key(value: str) -> str:
    """Review-only NFKC key; scientific +/# and numeric variants stay distinct."""
    value = unicodedata.normalize("NFKC", str(value)).translate(_DASHES).casefold()
    return re.sub(r"[^\w+#]+", " ", value).strip()


def pair_key(first_id: str, second_id: str) -> str:
    return "pair:" + _digest(sorted([str(first_id), str(second_id)]))[:24]


def pair_fingerprint(left: Dict[str, Any], right: Dict[str, Any]) -> str:
    values = sorted((str(item.get("canonical_id") or ""), str(item.get("fingerprint") or ""))
                    for item in (left, right))
    return _digest(values)


def _variant_signature(value: str) -> Dict[str, Any]:
    normalized = unicodedata.normalize("NFKC", str(value)).translate(_DASHES).casefold()
    tokens = formatting_key(normalized).split()
    family = sorted(set(tokens) & {"lora", "qlora", "dora", "adalora", "loraplus", "lora+", "lora++"})
    autodans = sorted(set(tokens) & {"ga", "hga"}) if "autodan" in tokens else []
    ablation = re.search(r"(?:\bw\s*/\s*o\b|\bwithout\b|\bwo\b|消融|去除|不含)\s*(.*)", normalized)
    return {
        "symbols": tuple(re.findall(r"[+#]+", normalized)),
        "numbers": tuple(re.findall(r"\d+(?:\.\d+)*", normalized)),
        "ablation": formatting_key(ablation.group(1)) if ablation else None,
        "size": sorted(set(tokens) & {"base", "large", "small", "tiny", "mini"}),
        "family": family, "autodan": autodans,
    }


def hard_variant_conflict(left_name: str, right_name: str) -> bool:
    """Reject explicit versions/ablations, never just a spelling difference.

    The same protection is useful for manually proposed merges. Ambiguous
    scope/subset qualifiers are warnings in candidates, not a hard verdict.
    """
    # Formatting alone discards punctuation: v1.1 and v1-1 would otherwise
    # match before their different numeric version signatures are inspected.
    first, second = _variant_signature(left_name), _variant_signature(right_name)
    for key in ("symbols", "numbers", "ablation", "size"):
        if first[key] != second[key] and (first[key] or second[key] or key == "ablation"):
            return True
    for key in ("family",):
        if first[key] and second[key] and first[key] != second[key]:
            return True
    if ("autodan" in formatting_key(left_name).split() and "autodan" in formatting_key(right_name).split()
            and first["autodan"] != second["autodan"]):
        return True
    return False


def _read_json(path: Path) -> Dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, UnicodeError, ValueError):
        return {}


def _readonly(config: Config) -> Optional[sqlite3.Connection]:
    if not config.db_path.is_file():
        return None
    try:
        connection = sqlite3.connect(config.db_path.resolve().as_uri() + "?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
        return connection
    except sqlite3.Error:
        return None


def _safe_wiki_path(config: Config, value: str) -> Optional[Path]:
    path = Path(str(value))
    path = path if path.is_absolute() else config.root / path
    try:
        path.resolve().relative_to(config.wiki_root.resolve())
    except (OSError, ValueError):
        return None
    return path.resolve()


def _strings(value: Any) -> List[str]:
    values = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    return list(dict.fromkeys(item.strip() for item in values if isinstance(item, str) and item.strip()))


def _claim_matches(claim: Dict[str, Any], kind: str, names: set[str]) -> bool:
    entries = claim.get("entities") if isinstance(claim.get("entities"), list) else []
    return any(isinstance(item, dict) and item.get("type") == kind
               and formatting_key(str(item.get("name") or "")) in names
               for item in entries)


def entity_inventory(config: Config) -> List[Dict[str, Any]]:
    """Read current entities without creating a DB, compiling, or editing data."""
    manifest = _read_json(config.wiki_root / "manifest.json")
    pages = manifest.get("pages") or []
    if not isinstance(pages, list):
        return []
    connection = _readonly(config)
    if connection is None:
        return []
    try:
        indexed = {}
        for row in connection.execute("SELECT id,title,type,path FROM wiki_pages WHERE type IN ('method','dataset','topic')"):
            indexed_path = Path(row["path"])
            if not indexed_path.is_absolute():
                indexed_path = config.root / indexed_path
            indexed[indexed_path.resolve()] = dict(row)
        aliases: Dict[int, List[str]] = {}
        for row in connection.execute("SELECT entity_id,alias FROM aliases"):
            aliases.setdefault(int(row["entity_id"]), []).append(str(row["alias"]))
        sources = {str(row["id"]): dict(row) for row in connection.execute("SELECT * FROM sources WHERE deleted_at IS NULL")}
        excluded = {_safe_wiki_path(config, value) for value in _strings(manifest.get("excluded_paths"))}
        excluded.update((config.wiki_root / value).resolve() for value in _strings(manifest.get("excluded_wiki_paths")))
        bundles: Dict[str, Dict[str, Any]] = {}
        # Parse at most once per source, and only when local definitions exist.
        # No cached model offset may act as an identity verdict.
        local_definitions = {}
        registry = load_entity_registry(config.root, wiki_root=config.wiki_root)
        result: List[Dict[str, Any]] = []
        seen_ids = set()
        for page in pages:
            if not isinstance(page, dict) or page.get("type") not in ENTITY_TYPES:
                continue
            path = _safe_wiki_path(config, str(page.get("path") or ""))
            row = indexed.get(path)
            if path is None or path in excluded or row is None or row["type"] != page["type"]:
                continue
            try:
                content = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
            front = parse_frontmatter(content)
            canonical_id = str(page.get("id") or front.get("canonical_id") or front.get("id") or "")
            if not canonical_id or canonical_id in seen_ids:
                continue
            if front.get("type") != page["type"] or str(front.get("canonical_id") or front.get("id") or canonical_id) != canonical_id:
                continue
            name = str(page.get("title") or front.get("title") or row["title"])
            names = list(dict.fromkeys([name, *_strings(page.get("aliases")), *_strings(front.get("aliases")),
                                       *aliases.get(int(row["id"]), [])]))
            display = str(front.get("display_title") or page.get("display_title") or name)
            source_ids = sorted(sid for sid in set(_strings(page.get("sources")) + _strings(front.get("sources")))
                                if _HASH.fullmatch(sid) and sid in sources)
            manifest_claims = [claim for claim in page.get("claims", []) if isinstance(claim, dict)] if isinstance(page.get("claims"), list) else []
            claims = {str(claim.get("claim_id")): claim for claim in manifest_claims if claim.get("claim_id")}
            normalized_names = {formatting_key(value) for value in [*names, display]}
            spec = {"id": canonical_id, "title": name, "type": page["type"], "aliases": names}
            source_spellings = {}
            definitions = []
            contexts = []
            for sid in source_ids:
                if sid not in local_definitions:
                    local_definitions[sid] = _local_definitions(config, sources[sid])
                scoped = page_entity_spellings(spec, sid, local_definitions[sid], registry)
                for definition in local_definitions[sid]:
                    if (definition["kind"] == page["type"] and definition["long"] in scoped and definition["short"] in scoped):
                        definitions.append({"source_id": sid, "short": definition["short"], "long": definition["long"],
                                            "evidence": definition["evidence"]})
                extra = [value for value in scoped if value not in names]
                if extra:
                    source_spellings[sid] = extra
                scoped_names = normalized_names | {formatting_key(value) for value in scoped}
                if sid not in bundles:
                    bundles[sid] = _read_json(config.root / "data" / "claims" / (sid + ".json"))
                bundle = bundles[sid]
                for claim in bundle.get("claims", []) if isinstance(bundle.get("claims"), list) else []:
                    if isinstance(claim, dict) and claim.get("claim_id") and _claim_matches(claim, page["type"], scoped_names):
                        claims[str(claim["claim_id"])] = claim
                raw = Path(str(sources[sid].get("raw_path") or ""))
                raw = raw if raw.is_absolute() else config.root / raw
                try:
                    stat = raw.stat()
                    file_revision = [stat.st_size, stat.st_mtime_ns]
                except OSError:
                    file_revision = None
                extraction = _read_json(config.root / "data" / "extractions" / (sid + ".json"))
                contexts.append([sid, sources[sid].get("updated_at"), file_revision, _digest(bundle), _digest(extraction)])
            supported = sum(is_current_support(claim) for claim in claims.values())
            try:
                portable_path = path.relative_to(config.root.resolve()).as_posix()
            except ValueError:
                portable_path = path.as_posix()
            entity = {"canonical_id": canonical_id, "type": str(page["type"]), "name": name,
                      "display_name": display, "aliases": names, "sources": source_ids,
                      "claims_count": len(claims), "supported_claims_count": supported,
                      "wiki_page_id": int(row["id"]), "path": portable_path}
            if definitions:
                entity["definitions"] = definitions
            if source_spellings:
                entity["source_spellings"] = source_spellings
            entity["fingerprint"] = _digest([entity, hashlib.sha256(content.encode()).hexdigest(), contexts, manifest_claims])
            result.append(entity)
            seen_ids.add(canonical_id)
        return sorted(result, key=lambda item: (item["type"], item["name"].casefold(), item["canonical_id"]))
    except sqlite3.Error:
        return []
    finally:
        connection.close()


def _tokens(value: str) -> List[str]:
    return [_PLURALS.get(token, token) for token in formatting_key(value).split()]


def _acronyms(value: str) -> set[str]:
    words = re.findall(r"[A-Za-z][A-Za-z0-9]*", unicodedata.normalize("NFKC", value))
    result = {word.casefold() for word in words if 2 <= len(word) <= 10 and word.isupper()}
    meaningful = [word for word in words if word.casefold() not in _GENERIC]
    if 2 <= len(meaningful) <= 8:
        result.add("".join(word[0] for word in meaningful).casefold())
    return result


def _compare_names(first: str, second: str) -> Tuple[float, List[Dict[str, str]], List[str]]:
    if hard_variant_conflict(first, second):
        return 0.0, [], []
    a, b = formatting_key(first), formatting_key(second)
    if not a or not b:
        return 0.0, [], []
    reasons: List[Dict[str, str]] = []
    warnings: List[str] = []
    if a == b:
        return .99, [{"code": "formatting", "message": "全半角、大小写、空白或标点归一化后名称一致。"}], warnings
    left, right = _tokens(first), _tokens(second)
    if left == right:
        return .96, [{"code": "plural", "message": "名称仅有保守识别的单复数或英美拼写差异。"}], warnings
    core_a, core_b = set(left) - _GENERIC, set(right) - _GENERIC
    score = 0.0
    if core_a and core_a == core_b:
        score = .91
        reasons.append({"code": "qualifier", "message": "主体名称一致，另一个名称增加了方法、攻击或数据集等用途后缀。"})
        warnings.append("用途名称不一定等于基础对象；请确认没有独立方法、变体或范围差异。")
    acronym_a, acronym_b = _acronyms(first), _acronyms(second)
    direct_acronym = (a in acronym_b or b in acronym_a
                      or " ".join(token for token in left if token not in _GENERIC) in acronym_b
                      or " ".join(token for token in right if token not in _GENERIC) in acronym_a)
    # A shared generic LLM/DAN/GA acronym inside two different full method
    # names is not a short-name/full-name relation (e.g. mutation vs diversity).
    if direct_acronym:
        score = max(score, .89)
        reasons.append({"code": "acronym", "message": "短名称与另一个名称的全称首字母或显式缩写可能对应。"})
        warnings.append("缩写可能一词多义，必须结合定义和原文确认。")
    overlap = core_a & core_b
    union = core_a | core_b
    jaccard = len(overlap) / len(union) if union else 0.0
    if len(overlap) >= 2 and jaccard >= .5:
        score = max(score, .72 + .16 * jaccard)
        reasons.append({"code": "tokens", "message": "名称的关键词有较多重叠，可能是限定词或范围差异。"})
    ratio = SequenceMatcher(None, a, b, autojunk=False).ratio()
    if min(len(a), len(b)) >= 5 and ratio >= .85:
        score = max(score, .70 + .20 * ratio)
        reasons.append({"code": "spelling", "message": "名称的字符序列相近，可能存在拼写或排版差异。"})
    # A distinctive common anchor can connect a named dataset and its subset
    # wording; it is explicitly not enough to merge the objects.
    named_a = {word.casefold() for word in re.findall(r"[A-Za-z][A-Za-z0-9]+", first)
               if len(word) >= 4 and any(char.isupper() for char in word[1:])}
    named_b = {word.casefold() for word in re.findall(r"[A-Za-z][A-Za-z0-9]+", second)
               if len(word) >= 4 and any(char.isupper() for char in word[1:])}
    if named_a & named_b:
        score = max(score, .81)
        reasons.append({"code": "named_anchor", "message": "共享一个具名对象词，可能是全库名称、子集名称或描述性名称。"})
    if score and core_a != core_b:
        warnings.append("主体限定词不同，可能是不同研究范围、数据子集或组件；不要仅凭名称确认。")
    return score, reasons, list(dict.fromkeys(warnings))


def definition_context(left, right):
    """Compare only reproduced, source-scoped definitions, never model-suggested aliases."""
    def expansion(text):
        return " ".join(token for token in _tokens(text) if token not in {"an", "a", "the"})

    def senses(entity):
        return {(formatting_key(d["short"]), expansion(d["long"])) for d in entity.get("definitions", [])}

    a, b = senses(left), senses(right)
    for short, long in a:
        if any(other_short == short and other_long != long for other_short, other_long in b):
            return "ambiguous"
    if a & b:
        return "shared_definition"
    for entries, other in ((a, right), (b, left)):
        spellings = {formatting_key(value) for value in [other["name"], *other["aliases"]]}
        expansions = {expansion(value) for value in spellings}
        if any(long in expansions or short in spellings for short, long in entries):
            return "defined"
    return ""


def _candidate_item(left: Dict[str, Any], right: Dict[str, Any], policy: Dict[str, Any],
                    include_rejected: bool = False) -> Optional[Dict[str, Any]]:
    if (left["canonical_id"] == right["canonical_id"] or left["type"] != right["type"]
            or hard_variant_conflict(left["name"], right["name"])):
        return None
    decisions = policy.get("decisions") if isinstance(policy.get("decisions"), dict) else {}
    best = (0.0, [], [])
    for first in left["aliases"]:
        for second in right["aliases"]:
            compared = _compare_names(first, second)
            if compared[0] > best[0]:
                best = compared
    score, reasons, warnings = best
    context = definition_context(left, right)
    if context == "ambiguous":
        warnings.append("不同来源为同一简称给出了不同全称；请分别查看论文中的定义，保留各自的指代。")
    elif context:
        score = max(score, .94)
        reasons.append({"code": "source_definition", "message": "论文原文中可定位的全称与简称为这对候选提供了消歧依据。"})
    if score < .79:
        return None
    common_sources = set(left["sources"]) & set(right["sources"])
    if common_sources:
        score = min(.995, score + .025)
        reasons.append({"code": "shared_source", "message": "两个名称出现在同一份资料中；共同来源只能辅助查找，不能证明是同一实体。"})
    identifier, fingerprint = pair_key(left["canonical_id"], right["canonical_id"]), pair_fingerprint(left, right)
    decision = decisions.get(identifier) or {}
    prior_fingerprint = decision.get("fingerprint") or decision.get("candidate_fingerprint")
    stale = bool(decision and not decision.get("keep_separate") and prior_fingerprint != fingerprint)
    rejected = decision.get("status") == "rejected" and not stale
    if rejected and not include_rejected:
        return None
    item = {"pair_id": identifier, "type": left["type"], "left": left, "right": right,
            "score": round(score, 4), "reasons": reasons, "warnings": warnings,
            "fingerprint": fingerprint}
    if stale:
        item["decision_stale"] = True
        item["warnings"] = [*warnings, "来源、名称或页面内容已变化，原审核决定仅属于旧上下文，请重新检查。"]
    if rejected:
        item["decision_rejected"] = True
    return item


def pair_candidate(config: Config, policy: Dict[str, Any], left_id: str, right_id: str,
                   include_rejected: bool = False) -> Optional[Dict[str, Any]]:
    """Evaluate just one pair by stable IDs, independent of list pagination."""
    inventory = {item["canonical_id"]: item for item in entity_inventory(config)}
    left, right = inventory.get(left_id), inventory.get(right_id)
    if left is None or right is None:
        return None
    return _candidate_item(left, right, policy, include_rejected)


def find_candidate(config: Config, policy: Dict[str, Any], pair_id: str,
                   include_rejected: bool = False) -> Optional[Dict[str, Any]]:
    """Locate an opaque pair hash, comparing names only for the matching pair.

    A list limit must not make a filtered candidate impossible to review. The
    IDs are hashed, so a lightweight ID-pair scan is necessary; expensive name
    and evidence comparisons still happen at most once, never for the corpus.
    """
    inventory = entity_inventory(config)
    for left, right in combinations(inventory, 2):
        if left["type"] == right["type"] and pair_key(left["canonical_id"], right["canonical_id"]) == pair_id:
            return _candidate_item(left, right, policy, include_rejected)
    return None


def candidates(config: Config, policy: Dict[str, Any], limit: int = 100,
               query: str = "", kind: str = "") -> Dict[str, Any]:
    inventory = entity_inventory(config)
    items = []
    hidden, hard_conflicts = 0, 0
    needle = formatting_key(query)
    for left, right in combinations(inventory, 2):
        if left["type"] != right["type"] or (kind and left["type"] != kind):
            continue
        if needle and not any(needle in formatting_key(value)
                              for item in (left, right) for value in [item["display_name"], *item["aliases"]]):
            continue
        if hard_variant_conflict(left["name"], right["name"]):
            hard_conflicts += 1
            continue
        item = _candidate_item(left, right, policy, include_rejected=True)
        if item is None:
            continue
        if item.pop("decision_rejected", False):
            hidden += 1
            continue
        items.append(item)
    items.sort(key=lambda item: (-item["score"], item["pair_id"]))
    return {"items": items[:max(1, min(1000, int(limit)))], "total": len(items),
            "snapshot": _digest([[item["canonical_id"], item["fingerprint"]] for item in inventory]),
            "summary": {"entities": len(inventory), "candidates": len(items), "rejected_hidden": hidden,
                        "hard_variant_pairs_excluded": hard_conflicts, "model_calls": 0,
                        "score_note": "分数仅用于排序疑似重复，不代表同一实体的概率。"}}


def _validated_document(config: Config, record: Dict[str, Any]) -> Any:
    sid = str(record.get("id") or "")
    if not _HASH.fullmatch(sid) or record.get("deleted_at") or str(record.get("sha256") or "") != sid:
        return None
    path = Path(str(record.get("raw_path") or ""))
    path = path if path.is_absolute() else config.root / path
    try:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != sid:
            return None
        extraction = config.root / "data" / "extractions" / (sid + ".json")
        if extraction.is_file():
            payload = _read_json(extraction)
            if str(payload.get("source_hash") or "") != sid:
                return None
            return parse_for_paper(path, StructuredPaper.from_dict(payload))
        return parse_file(path)
    except (OSError, ValueError, RuntimeError):
        return None


def _local_definitions(config, record, document=None):
    sid = str(record.get("id") or "")
    if not _HASH.fullmatch(sid):
        return ()
    payload = _read_json(config.root / "data" / "extractions" / (sid + ".json"))
    meta = payload.get("extraction_meta")
    if payload.get("source_hash") != sid or not isinstance(meta, dict) or META_KEY not in meta:
        return ()
    try:
        document = document if document is not None else _validated_document(config, record)
        return validated_document_aliases(StructuredPaper.from_dict(payload), document) if document is not None else ()
    except (OSError, ValueError, TypeError, AttributeError):
        return ()


def _evidence_row(record: Dict[str, Any], title: str, page: int, start: int, end: int,
                  text: str, kind: str, **details: Any) -> Dict[str, Any]:
    return {"kind": kind, "source_id": record["id"], "source_hash": record["id"],
            "source_title": title or record.get("original_name") or record["id"],
            "original_name": record.get("original_name") or "", "source_hash_verified": True,
            "page": page, "page_number": page, "char_start": start, "char_end": end,
            "locator": f"page:{page}#chars={start}-{end}", "text": text,
            "verification_status": "supported" if kind == "supported" else "not_reviewed",
            **details}


def entity_evidence(config: Config, entity: Dict[str, Any], max_sources: int = 3) -> List[Dict[str, Any]]:
    """Exact, current source excerpts, with supported claims clearly separate.

    Discovery excerpts may contain a nearby definition but remain unreviewed.
    No personal notes, stale hashes, unlocated quotes or model results enter it.
    """
    connection = _readonly(config)
    if connection is None:
        return []
    try:
        current = next((value for value in entity_inventory(config)
                        if value["canonical_id"] == entity.get("canonical_id")), None)
        if current is None or (entity.get("fingerprint") and entity["fingerprint"] != current["fingerprint"]):
            return []
        manifest = _read_json(config.wiki_root / "manifest.json")
        page = next((value for value in manifest.get("pages", [])
                     if isinstance(value, dict) and value.get("id") == current["canonical_id"]), {})
        claims = page.get("claims", []) if isinstance(page.get("claims"), list) else []
        result = []
        names = sorted(set([current["name"], *current["aliases"]]), key=lambda value: (-len(value), value))
        acronyms = {value for name in names for value in _acronyms(name)
                    if 3 <= len(value) <= 10 and value in formatting_key(name).split()}
        # A first CamelCase anchor is a discovery term, not a new identity alias.
        anchors = {word for name in names for word in re.findall(r"\b[A-Za-z][A-Za-z0-9]+\b", name)
                   if len(word) >= 4 and any(char.isupper() for char in word[1:])}
        terms = list(dict.fromkeys([*names, *sorted(acronyms), *sorted(anchors)]))
        registry = load_entity_registry(config.root, wiki_root=config.wiki_root)
        spec = {"id": current["canonical_id"], "title": current["name"],
                "type": current["type"], "aliases": current["aliases"]}
        for sid in current["sources"][:max(1, min(10, int(max_sources)))]:
            row = connection.execute("SELECT * FROM sources WHERE id=? AND deleted_at IS NULL", (sid,)).fetchone()
            if row is None:
                continue
            record = dict(row)
            document = _validated_document(config, record)
            if document is None:
                continue
            parser_identity = document_parser_identity(document)
            scoped_terms = list(dict.fromkeys([
                *page_entity_spellings(spec, sid, _local_definitions(config, record, document), registry), *terms]))
            paper = connection.execute("SELECT title FROM papers WHERE id=?", (sid,)).fetchone()
            title = str(paper["title"]) if paper else ""
            pages = {int(value.number): value.text for value in document.pages}
            bundle_path = config.root / "data" / "claims" / (sid + ".json")
            bundle = _read_json(bundle_path) if bundle_path.is_file() else None
            current_claims = {str(value.get("claim_id")): value for value in (bundle or {}).get("claims", [])
                              if isinstance(value, dict) and value.get("claim_id")} if isinstance((bundle or {}).get("claims"), list) else {}
            for claim in claims:
                if not isinstance(claim, dict) or claim.get("source_id") != sid or not is_current_support(claim):
                    continue
                if bundle is not None:
                    reviewed = current_claims.get(str(claim.get("claim_id"))) or {}
                    if (bundle.get("source_id") != sid or not is_current_support(reviewed)
                            or reviewed.get("statement") != claim.get("statement")):
                        continue
                span = claim.get("evidence") or {}
                if any(span.get(key) and span[key] != parser_identity.get(key)
                       for key in ("parser_id", "parser_version")):
                    continue
                try:
                    number, start, end = int(span.get("page_number")), int(span.get("char_start")), int(span.get("char_end"))
                    quote = str(span.get("quote") or span.get("evidence_text") or "")
                    if quote and 0 <= start < end <= len(pages.get(number, "")) and pages[number][start:end] == quote:
                        result.append(_evidence_row(record, title, number, start, end, quote, "supported",
                                                    claim_id=claim.get("claim_id"), statement=claim.get("statement") or "",
                                                    **parser_identity))
                        break
                except (TypeError, ValueError):
                    continue
            found = False
            for number, text in pages.items():
                for term in scoped_terms:
                    pattern = re.escape(term).replace(r"\ ", r"\s+")
                    if re.search(r"[A-Za-z0-9]", term):
                        pattern = r"(?<!\w)" + pattern + r"(?!\w)"
                    match = re.search(pattern, text, re.I)
                    if match is None:
                        continue
                    start, end = max(0, match.start() - 140), min(len(text), match.end() + 220)
                    # Exact slice: boundaries are never supplied by a model.
                    result.append(_evidence_row(record, title, number, start, end, text[start:end], "raw_excerpt",
                                                match_term=term, note="仅用于比较名称与原文上下文，不是已审核事实。",
                                                **parser_identity))
                    found = True
                    break
                if found:
                    break
        return result
    except sqlite3.Error:
        return []
    finally:
        connection.close()
