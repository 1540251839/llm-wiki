"""Typed identities, reviewed aliases and reproducible compiler redirects."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .manager import normalize_name


ENTITY_TYPES = {"method", "dataset", "topic"}
DEFAULT_ALIASES = [
    {
        "type": "method", "name": "Dempster–Shafer theory",
        "aliases": ["Dempster-Shafer theory", "Dempster–Shafer theory", "Dempster Shafer theory",
                    "D-S证据理论", "D-S 证据理论", "Dempster-Shafer 证据理论", "Dempster–Shafer 证据理论"],
    },
    {"type": "dataset", "name": "LeCaRD", "aliases": ["LeCaRD"]},
    {"type": "dataset", "name": "ELAM", "aliases": ["ELAM"]},
    # These are declared synonyms, not substring/acronym inference. Keep the
    # established short canonical names so adding aliases does not change IDs.
    {
        "type": "method", "name": "LoRA", "name_zh": "低秩适配",
        "aliases": ["Low-Rank Adaptation", "Low-Rank Adaptation (LoRA)",
                    "低秩适配", "低秩适应", "低秩适配 (LoRA)", "低秩适应 (LoRA)"],
    },
    {
        "type": "topic", "name": "Named Entity Recognition", "name_zh": "命名实体识别",
        "aliases": ["Named Entity Recognition (NER)", "NER", "命名实体识别",
                    "命名实体识别 (NER)", "命名实体识别 (Named Entity Recognition)",
                    "命名实体识别 (Named Entity Recognition (NER))"],
    },
    {
        "type": "topic", "name": "large language models", "name_zh": "大语言模型",
        "aliases": ["large language models (LLMs)", "LLMs", "大语言模型",
                    "大语言模型 (LLMs)", "大语言模型 (large language models)"],
    },
    {
        "type": "method", "name": "RoPE", "name_zh": "旋转位置编码",
        "aliases": ["旋转位置编码", "旋转位置编码 (RoPE)"],
    },
    # Confirmed in the local paper's explicit expansion/translation. Do not
    # include variants such as SGPL-1 or individual architecture components.
    {
        "type": "method", "name": "SG-PL", "name_zh": "结构引导提示学习",
        "aliases": ["Structure-Guided Prompt Learning", "Structure-Guided Prompt Learning (SG-PL)",
                    "结构引导提示学习", "结构引导提示学习 (SG-PL)"],
    },
    {
        "type": "method", "name": "MCRF", "name_zh": "掩蔽条件随机场",
        "aliases": ["Masked Conditional Random Field", "Masked Conditional Random Field (MCRF)",
                    "掩蔽条件随机场", "掩蔽条件随机场 (MCRF)"],
    },
    {
        "type": "method", "name": "Sparse Gated Attention", "name_zh": "稀疏门控注意力机制",
        "aliases": ["稀疏门控注意力机制", "稀疏门控注意力"],
    },
]


def entity_id(kind: str, name: str) -> str:
    # This is the historical identity function. More generous display/matching
    # normalization below must never silently rebase an already-published ID.
    return kind + ":" + hashlib.sha256(normalize_name(name).encode("utf-8")).hexdigest()[:16]


def entity_match_key(value: str) -> str:
    """Normalize typography only; never infer an acronym or semantic synonym.

    Preserve scientific +/# variants and decimal version punctuation. The raw
    name remains available in aliases and source evidence without modification.
    """
    value = unicodedata.normalize("NFKC", str(value))
    value = "".join(char for char in value if unicodedata.category(char) != "Cf").casefold()
    return re.sub(r"\s+", " ", re.sub(r"[^\w+#]|_", lambda match: (
        "." if match.group() == "." and 0 < match.start() < len(value) - 1
        and value[match.start() - 1].isdigit() and value[match.start() + 1].isdigit()
        else " "
    ), value)).strip()


def _new_entity_id(kind: str, name: str) -> str:
    normalized = unicodedata.normalize("NFKC", name)
    normalized = "".join(char for char in normalized if unicodedata.category(char) != "Cf")
    # New decimal version names must not receive the same identity as a
    # differently-punctuated experimental variant. Historical IDs are seeded
    # from the manifest and do not use this new-identity-only protection.
    if re.search(r"\d\.\d", normalized):
        return kind + ":" + hashlib.sha256(entity_match_key(normalized).encode()).hexdigest()[:16]
    return entity_id(kind, normalized)


def empty_entity_policy() -> Dict[str, Any]:
    return {"schema_version": 1, "revision": 0, "groups": [], "redirects": [],
            "decisions": {}, "history": []}


def _checked_id(value: Any, kind: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(re.escape(kind) + r":[0-9a-f]{16}", value):
        raise ValueError("实体身份必须为相同类型的稳定 canonical_id。")
    return value


def _checked_record(record: Any, *, persistent: bool) -> Dict[str, Any]:
    if not isinstance(record, dict):
        raise ValueError("实体别名组必须为对象。")
    kind, name = record.get("type"), record.get("name")
    if not isinstance(kind, str) or kind not in ENTITY_TYPES or not isinstance(name, str) or not name.strip():
        raise ValueError("实体别名必须指定 method、dataset 或 topic 类型及非空名称。")
    aliases = record.get("aliases", [])
    if not isinstance(aliases, list) or any(not isinstance(value, str) or not value.strip() for value in aliases):
        raise ValueError("实体别名必须为非空字符串列表。")
    name_zh = record.get("name_zh", "")
    if not isinstance(name_zh, str):
        raise ValueError("实体中文展示名称必须为字符串。")
    result = {"type": kind, "name": name.strip(), "canonical_id": (
        _checked_id(record.get("canonical_id"), kind) if persistent else entity_id(kind, name)
    ), "aliases": list(dict.fromkeys([name.strip(), *[value.strip() for value in aliases]]))}
    if name_zh.strip():
        result["name_zh"] = name_zh.strip()
    return result


def validate_entity_policy(policy: Any) -> Dict[str, Any]:
    """Validate a complete trusted policy without touching files or source data.

    Persisted IDs are accepted only through this administrative contract. Model
    extraction records passed to EntityRegistry(aliases=...) still cannot set
    their own identity. Alias collision checks happen after redirect resolution.
    """
    if not isinstance(policy, dict) or type(policy.get("schema_version")) is not int or policy.get("schema_version") != 1:
        raise ValueError("实体治理文件 schema_version 必须为 1。")
    revision = policy.get("revision", 0)
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
        raise ValueError("实体治理 revision 必须为非负整数。")
    if not isinstance(policy.get("groups", []), list) or not isinstance(policy.get("redirects", []), list):
        raise ValueError("实体治理 groups 和 redirects 必须为列表。")
    if not isinstance(policy.get("decisions", {}), dict) or not isinstance(policy.get("history", []), list):
        raise ValueError("实体治理 decisions/history 格式无效。")
    groups = [_checked_record(record, persistent=True) for record in policy.get("groups", [])]
    ids = [record["canonical_id"] for record in groups]
    if len(ids) != len(set(ids)):
        raise ValueError("同一实体 canonical_id 不能重复声明。")
    redirects, targets = [], {}
    for record in policy.get("redirects", []):
        if not isinstance(record, dict) or not isinstance(record.get("type"), str) or record.get("type") not in ENTITY_TYPES:
            raise ValueError("实体重定向必须指定有效类型。")
        kind = record["type"]
        source = _checked_id(record.get("from_id"), kind)
        target = _checked_id(record.get("to_id"), kind)
        if source == target or source in targets:
            raise ValueError("实体重定向不能指向自身或重复声明。")
        entry = {"type": kind, "from_id": source, "to_id": target}
        for key in ("from_page_id", "from_path"):
            if key in record:
                entry[key] = record[key]
        if "from_page_id" in entry and (not isinstance(entry["from_page_id"], int)
                                        or isinstance(entry["from_page_id"], bool) or entry["from_page_id"] <= 0):
            raise ValueError("重定向旧页面 ID 必须为正整数。")
        if "from_path" in entry:
            path = entry["from_path"]
            if not isinstance(path, str) or not path or Path(path).is_absolute() or ".." in Path(path).parts:
                raise ValueError("重定向旧页面必须使用安全相对路径。")
        targets[source] = target
        redirects.append(entry)
    available = set(ids) | {entity_id(item["type"], item["name"]) for item in DEFAULT_ALIASES}
    for source in targets:
        visited, current = set(), source
        while current in targets:
            if current in visited:
                raise ValueError("实体重定向不能形成循环。")
            visited.add(current)
            current = targets[current]
        if current not in available:
            raise ValueError("实体重定向的最终目标必须存在于已登记别名组。")
    result = {"schema_version": 1, "revision": revision, "groups": groups,
              "redirects": redirects, "decisions": dict(policy.get("decisions", {})),
              "history": list(policy.get("history", []))}
    # Constructing the projection also rejects conflicting default/local aliases.
    EntityRegistry._from_validated_policy(result)
    return result


class EntityRegistry:
    """Only an explicitly declared alias can select another display name.

    Caller-supplied canonical IDs are not accepted from model extractions. The
    registry derives identity from the registered name and keeps entity types
    separate, so a dataset and a method with the same name cannot be merged.
    """

    def __init__(self, aliases: Optional[Iterable[Dict[str, Any]]] = None):
        self._lookup: Dict[tuple, Dict[str, Any]] = {}
        self._exact_lookup: Dict[tuple, Dict[str, Any]] = {}
        self._ambiguous: set = set()
        self._strict_keys: set = set()
        self._seen: Dict[str, Dict[str, Any]] = {}
        self._declared: Dict[str, Dict[str, Any]] = {}
        self.redirects: List[Dict[str, Any]] = []
        self._redirect_ids: Dict[str, str] = {}
        self._paper_policy_ids: set = set()
        self._paper_rejections: set = set()
        self.policy_fingerprint = self._fingerprint([], [])
        for record in [*DEFAULT_ALIASES, *(list(aliases) if aliases is not None else [])]:
            self._add(_checked_record(record, persistent=False))

    @staticmethod
    def _fingerprint(groups: List[Dict[str, Any]], redirects: List[Dict[str, Any]]) -> str:
        # Audit/decision timestamps do not alter the compilation projection.
        payload = {"groups": sorted(groups, key=lambda item: item["canonical_id"]),
                   "redirects": sorted(redirects, key=lambda item: item["from_id"])}
        return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                        separators=(",", ":")).encode()).hexdigest()

    @classmethod
    def _from_validated_policy(cls, policy: Dict[str, Any]) -> "EntityRegistry":
        registry = cls.__new__(cls)
        registry._lookup, registry._seen, registry._declared, registry._exact_lookup = {}, {}, {}, {}
        registry._ambiguous, registry._strict_keys = set(), set()
        registry.redirects = [dict(item) for item in policy["redirects"]]
        registry._redirect_ids = {item["from_id"]: item["to_id"] for item in registry.redirects}
        registry.policy_fingerprint = cls._fingerprint(policy["groups"], registry.redirects)
        records = [_checked_record(item, persistent=False) for item in DEFAULT_ALIASES]
        records += [dict(item) for item in policy["groups"]]
        # The target's chosen name is authoritative; redirected source aliases
        # are attached to that identity, never promoted to new canonical IDs.
        preferred = {}
        policy_ids = {item["canonical_id"] for item in policy["groups"]}
        registry._paper_policy_ids = policy_ids
        registry._paper_rejections = {key for key, value in policy.get("decisions", {}).items()
                                      if isinstance(value, dict) and value.get("status") == "rejected"}
        for event in policy.get("history", []):
            if event.get("action") == "merge" and event.get("undone_by") and event.get("left_id") and event.get("right_id"):
                registry._paper_rejections.add(_identity_pair(event["left_id"], event["right_id"]))
        for item in records:
            identity = item["canonical_id"]
            if identity in registry._redirect_ids:
                continue
            old = preferred.get(identity, {})
            preferred[identity] = {**old, **item, "aliases": list(dict.fromkeys([
                *old.get("aliases", []), *item["aliases"]
            ]))}
        for record in records:
            canonical_id = registry.resolve_id(record["canonical_id"])
            target = preferred.get(canonical_id)
            if target is None:
                raise ValueError("实体重定向目标缺少有效别名组。")
            merged = {**target, "aliases": list(dict.fromkeys([
                *target["aliases"], *record["aliases"]
            ]))}
            registry._add(merged, allow_display_override=True, allow_anchor_collision=True,
                          strict=record["canonical_id"] not in policy_ids)
        return registry

    def _add(self, record: Dict[str, Any], *, allow_display_override: bool = False,
             allow_anchor_collision: bool = False, strict: bool = True) -> None:
        kind, name, canonical_id = record["type"], record["name"], record["canonical_id"]
        values = record["aliases"]
        entity = self._declared.get(canonical_id)
        name_zh = record.get("name_zh", "")
        if entity is None:
            entity = {"type": kind, "name": name, "canonical_id": canonical_id, "aliases": []}
            self._declared[canonical_id] = entity
        elif allow_display_override:
            entity["name"] = name
        if name_zh:
            if entity.get("name_zh") and entity["name_zh"] != name_zh and not allow_display_override:
                raise ValueError("同一实体的中文展示名称发生冲突：" + name)
            entity["name_zh"] = name_zh
        for value in values:
            key = (kind, entity_match_key(value))
            if not key[1]:
                raise ValueError("实体名称不能只包含排版字符。")
            is_explicit_alias = key[1] != entity_match_key(name)
            exact = self._exact_lookup.get((kind, value))
            if exact and exact["canonical_id"] != canonical_id:
                raise ValueError("同类型实体的显式别名发生冲突：" + value)
            old = self._lookup.get(key)
            collision = old and old["canonical_id"] != canonical_id
            if collision or key in self._ambiguous:
                if not allow_anchor_collision or strict or is_explicit_alias or key in self._strict_keys:
                    raise ValueError("同类型实体的显式别名发生冲突：" + value)
                self._ambiguous.add(key)
                self._lookup.pop(key, None)
            else:
                self._lookup[key] = entity
            self._exact_lookup[(kind, value)] = entity
            if strict or is_explicit_alias:
                self._strict_keys.add(key)
        entity["aliases"] = list(dict.fromkeys([*entity["aliases"], *values]))

    def seed_identity(self, record: Dict[str, Any]) -> None:
        """Anchor a compiler-owned historical spelling without inventing a merge."""
        record = _checked_record(record, persistent=True)
        existing = self._lookup.get((record["type"], entity_match_key(record["name"])))
        if existing and existing["canonical_id"] != record["canonical_id"] and (
            record["type"], entity_match_key(record["name"])
        ) in self._strict_keys:
            # A declared policy/default alias already owns this name. Historical
            # split files remain excluded; do not undo an explicit known alias.
            return
        target_id = self.resolve_id(record["canonical_id"])
        if target_id != record["canonical_id"]:
            target = self._declared[target_id]
            record = {**target, "aliases": list(dict.fromkeys([*target["aliases"], *record["aliases"]]))}
        self._add(record, allow_anchor_collision=True, strict=False)

    def resolve_id(self, canonical_id: str) -> str:
        current, visited = canonical_id, set()
        while current in self._redirect_ids:
            if current in visited:
                raise ValueError("实体重定向不能形成循环。")
            visited.add(current)
            current = self._redirect_ids[current]
        return current

    def resolve(self, kind: str, name: str) -> Dict[str, Any]:
        name = str(name).strip()
        if kind not in ENTITY_TYPES or not name:
            raise ValueError("不支持的实体类型或空名称。")
        key = (kind, entity_match_key(name))
        if not key[1]:
            raise ValueError("实体名称不能只包含排版字符。")
        record = self._exact_lookup.get((kind, name)) or self._lookup.get(key)
        if record is None and key in self._ambiguous:
            raise ValueError("排版匹配存在多个已登记实体，请先在实体治理中确认合并：" + name)
        if record is None:
            canonical_id = self.resolve_id(_new_entity_id(kind, name))
            record = self._declared.get(canonical_id)
            if record and entity_match_key(record["name"]) != key[1]:
                # Decimal versions must not alias e.g. v1.1 with v1-1 merely
                # because the legacy ID function once discarded punctuation.
                canonical_id = kind + ":" + hashlib.sha256(key[1].encode()).hexdigest()[:16]
                record = self._declared.get(canonical_id)
            if record is None:
                record = {"type": kind, "name": name, "canonical_id": canonical_id, "aliases": [name]}
                self._declared[canonical_id] = record
            self._lookup[key] = record
            self._exact_lookup[(kind, name)] = record
        self._seen[record["canonical_id"]] = record
        return {**record, "aliases": list(record["aliases"])}

    def permits_document_alias(self, kind: str, alias: str, target_id: str) -> bool:
        """Local source definitions cannot override declared aliases or decisions.

        Inspect rather than resolve: a paper-local abbreviation must not create
        a global identity solely as a side effect of checking it.
        """
        key = (kind, entity_match_key(alias))
        if key in self._ambiguous:
            return False
        existing = self._exact_lookup.get((kind, alias)) or self._lookup.get(key)
        identity = existing["canonical_id"] if existing else self.resolve_id(_new_entity_id(kind, alias))
        if identity == target_id:
            return True
        if existing and (key in self._strict_keys or identity in self._paper_policy_ids):
            return False
        pair = "pair:" + hashlib.sha256(json.dumps(sorted([identity, target_id]),
            ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:24]
        return pair not in self._paper_rejections

    def records(self) -> List[Dict[str, Any]]:
        return [self._seen[key] for key in sorted(self._seen)]

    def permits_auto_pair(self, first: str, second: str) -> bool:
        """A manual separation also applies to aliases of either identity."""
        if not self._paper_rejections:
            return True
        left, right = {first}, {second}
        for old in self._redirect_ids:
            target = self.resolve_id(old)
            if target == first:
                left.add(old)
            elif target == second:
                right.add(old)
        return all(_identity_pair(a, b) not in self._paper_rejections for a in left for b in right)

    def apply_auto_redirect(self, row: Dict[str, Any]) -> bool:
        """Unify lookups for a projected pair without editing the reviewed policy."""
        kind = row.get("type")
        source, target = self._declared.get(row.get("from_id")), self._declared.get(row.get("to_id"))
        if not source or not target or kind != source["type"] or kind != target["type"] or source is target:
            return False
        old_id, new_id = source["canonical_id"], target["canonical_id"]
        if not self.permits_auto_pair(old_id, new_id):
            return False
        target["aliases"] = list(dict.fromkeys([*target["aliases"], *source["aliases"]]))
        for lookup in (self._lookup, self._exact_lookup):
            for key, value in lookup.items():
                if value is source:
                    lookup[key] = target
        for alias in source["aliases"]:
            key = (kind, entity_match_key(alias))
            if key in self._ambiguous and all(
                value is target for (k, s), value in self._exact_lookup.items()
                if k == kind and entity_match_key(s) == key[1]
            ):
                self._ambiguous.remove(key)
                self._lookup[key] = target
        self._redirect_ids[old_id] = new_id
        self.redirects.append(dict(row))
        del self._declared[old_id]
        if self._seen.pop(old_id, None):
            self._seen[new_id] = target
        return True


def _identity_pair(first, second):
    wire = json.dumps(sorted([first, second]), ensure_ascii=False, separators=(",", ":"))
    return "pair:" + hashlib.sha256(wire.encode()).hexdigest()[:24]


def canonical_entity(kind: str, name: str) -> Dict[str, Any]:
    """Historical source-verification aliases, intentionally not local policy.

    Verification artifacts retain their original matching/identity semantics.
    Administrative typography normalization belongs to the Wiki projection and
    must not broaden source associations or re-number cached Claim identities.
    """
    name = str(name).strip()
    if kind not in ENTITY_TYPES or not name:
        raise ValueError("不支持的实体类型或空名称。")
    key = normalize_name(name)
    for record in DEFAULT_ALIASES:
        if record["type"] != kind:
            continue
        values = [record["name"], *record.get("aliases", [])]
        if any(normalize_name(value) == key for value in values):
            entity = {"type": kind, "name": record["name"],
                      "canonical_id": entity_id(kind, record["name"]),
                      "aliases": list(dict.fromkeys(values))}
            if record.get("name_zh"):
                entity["name_zh"] = record["name_zh"]
            return entity
    return {"type": kind, "name": name, "canonical_id": entity_id(kind, name), "aliases": [name]}


def registry_from_policy(policy: Dict[str, Any]) -> EntityRegistry:
    return EntityRegistry._from_validated_policy(validate_entity_policy(policy))


def load_entity_registry(root: Path, wiki_root: Optional[Path] = None, *, include_automatic: bool = True) -> EntityRegistry:
    """Read the administrative policy fail-closed, without creating any file."""
    path = Path(root) / "data" / "entity_governance.json"
    if path.exists():
        try:
            policy = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError("实体治理文件无法读取，已停止实体投影。") from exc
        registry = registry_from_policy(policy)
    else:
        registry = EntityRegistry()
    manifest_path = (Path(wiki_root) if wiki_root is not None else Path(root) / "wiki") / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return registry
    if not isinstance(manifest, dict) or manifest.get("compiler") not in {
        "researchwiki.compiler.v1", "researchwiki.compiler.v2"
    }:
        return registry
    if not isinstance(manifest.get("pages", []), list) or not isinstance(manifest.get("entities", []), list):
        return registry
    trusted_ids = set(registry._declared) | set(registry._redirect_ids)
    policy_ids = set()
    if path.exists():
        policy_ids = {item.get("canonical_id") for item in policy.get("groups", []) if isinstance(item, dict)}
        policy_ids.update(item.get("from_id") for item in policy.get("redirects", []) if isinstance(item, dict))
    active_ids = {item["id"] for item in manifest.get("pages", [])
                  if isinstance(item, dict) and isinstance(item.get("id"), str)}
    # Recompute from individual names on compilation. Otherwise yesterday's
    # inferred alias could become its own proof when a paper changes.
    automatic = [row for row in manifest.get("auto_merges", []) if isinstance(row, dict)]
    participating = {row.get(key) for row in automatic for key in ("from_id", "to_id")}
    originals = [row for row in manifest.get("auto_merge_inputs", [])
                 if isinstance(row, dict) and row.get("canonical_id") in participating]
    records = [row for row in manifest.get("entities", [])
               if isinstance(row, dict) and row.get("canonical_id") not in participating]
    seed_ids = active_ids | participating
    for record in [*records, *originals]:
        if (not isinstance(record, dict) or not isinstance(record.get("canonical_id"), str)
                or record.get("canonical_id") not in seed_ids):
            continue
        kind, name, identity = record.get("type"), record.get("name"), record.get("canonical_id")
        if identity in policy_ids:
            # An undo/admin update is authoritative. The old manifest may still
            # carry merged aliases; re-seeding those would undo the undo itself.
            continue
        if not isinstance(kind, str) or kind not in ENTITY_TYPES or not isinstance(name, str) or not name.strip():
            continue
        if identity not in {entity_id(kind, name), _new_entity_id(kind, name)} and identity not in trusted_ids:
            continue
        try:
            record = _checked_record(record, persistent=True)
        except ValueError:
            continue
        registry.seed_identity(record)
    if include_automatic:
        for row in automatic:
            registry.apply_auto_redirect(row)
    return registry
