"""Human-approved entity identity changes, independent of factual verification.

Previews are read-only and short-lived. Publication rebuilds local projections
inside a SQLite/file rollback boundary; it never invokes an LLM or embeddings.
"""
from __future__ import annotations

import copy
import hashlib
import json
import secrets
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

from ..compilation import CompilationService
from ..config import Config
from ..extraction.metadata_refresh import _TransactionConnection, _snapshot, _restore
from ..graph import extract_graph
from ..index.database import Database
from .entities import empty_entity_policy, validate_entity_policy, load_entity_registry, entity_match_key
from .entity_candidates import candidates, entity_inventory, entity_evidence, pair_key, pair_fingerprint, hard_variant_conflict, definition_context, formatting_key, _claim_matches, find_candidate
from .manager import WikiManager, parse_frontmatter, NOTE_START, NOTE_END


class GovernanceConflict(ValueError):
    """The reviewed snapshot is no longer safe to publish."""


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":")).encode()).hexdigest()


def _state(policy: Dict[str, Any]) -> Dict[str, Any]:
    return copy.deepcopy({key: policy[key] for key in ("groups", "redirects", "decisions")})


class EntityGovernanceService:
    def __init__(self, config: Config):
        self.config = config
        self.path = config.root / "data" / "entity_governance.json"
        self._previews: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()

    def policy(self) -> Dict[str, Any]:
        if not self.path.exists():
            return empty_entity_policy()
        return validate_entity_policy(json.loads(self.path.read_text(encoding="utf-8")))

    @staticmethod
    def _revision(policy: Dict[str, Any], revision: int) -> None:
        if revision != policy["revision"]:
            raise GovernanceConflict("资料或治理规则已更新，请刷新后重新核对。")

    def _inventory(self) -> Dict[str, Dict[str, Any]]:
        return {item["canonical_id"]: item for item in entity_inventory(self.config)}

    @staticmethod
    def _snapshot_id(inventory: Dict[str, Dict[str, Any]]) -> str:
        return _digest(sorted((key, value["fingerprint"]) for key, value in inventory.items()))

    def _materialize(self, policy: Dict[str, Any], inventory: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        result = copy.deepcopy(policy)
        known = {item["canonical_id"] for item in result["groups"]}
        manifest = CompilationService(self.config).manifest()
        inputs = {item["canonical_id"]: item for item in manifest.get("auto_merge_inputs", [])}
        for entity in inventory.values():
            if entity["canonical_id"] in known:
                continue
            # A separate manual change must not promote inferred aliases to an
            # administrative decision that survives later disambiguation.
            if entity["canonical_id"] in inputs:
                result["groups"].append(dict(inputs[entity["canonical_id"]]))
                continue
            front = parse_frontmatter((self.config.root / entity["path"]).read_text(encoding="utf-8"))
            group = {key: entity[key] for key in ("type", "canonical_id", "name", "aliases")}
            if front.get("name_zh"):
                group["name_zh"] = front["name_zh"]
            result["groups"].append(group)
        return validate_entity_policy(result)

    def list(self, kind: str = "", query: str = "", limit: int = 100) -> Dict[str, Any]:
        policy = self.policy()
        inventory = self._inventory()
        latest = self._undoable(policy)
        history = [{key: value for key, value in item.items() if key != "before"}
                   for item in reversed(policy["history"])]
        for item in history:
            item["can_undo"] = item["id"] == latest
        # The catalogue also lets a user register the first persistent alias.
        groups = [dict(item) for item in inventory.values()
                  if (not kind or item["type"] == kind) and
                  (not query or query.casefold() in " ".join([item["name"], *item["aliases"]]).casefold())]
        automatic = [row for row in CompilationService(self.config).manifest().get("auto_merges", [])
                     if (not kind or row["type"] == kind) and
                     (not query or any(query.casefold() in row[key].casefold() for key in ("from_name", "to_name")))]
        return {"revision": policy["revision"], "candidates": candidates(self.config, policy, limit, query, kind),
                "auto_merges": automatic,
                "groups": groups, "history": history, "model_requests": 0}

    def detail(self, pair_id: str) -> Dict[str, Any]:
        policy = self.policy()
        candidate = find_candidate(self.config, policy, pair_id)
        if not candidate:
            raise GovernanceConflict("该候选已变化或已处理，请刷新候选列表。")
        return {"candidate": candidate, "revision": policy["revision"],
                "left_evidence": entity_evidence(self.config, candidate["left"]),
                "right_evidence": entity_evidence(self.config, candidate["right"])}

    def _token(self, proposal: Dict[str, Any]) -> str:
        with self._lock:
            self._previews = {key: value for key, value in self._previews.items() if value["expires"] > time.monotonic()}
            if len(self._previews) >= 256:
                self._previews.pop(next(iter(self._previews)))
            token = secrets.token_urlsafe(32)
            self._previews[token] = {**proposal, "expires": time.monotonic() + 600}
        return token

    def _impact(self, entities: list[Dict[str, Any]], merge: bool) -> Dict[str, Any]:
        claims, notes = set(), 0
        for entity in entities:
            content = (self.config.root / entity["path"]).read_text(encoding="utf-8")
            personal = WikiManager(self.config.wiki_root)._user_notes(content)
            notes += bool(personal.replace(NOTE_START, "").replace(NOTE_END, "").strip())
            for sid in entity["sources"]:
                path = self.config.root / "data" / "claims" / (sid + ".json")
                if path.is_file():
                    names = {formatting_key(value) for value in [entity["name"], *entity["aliases"]]}
                    #新增 明确指定utf8，修复合并知识对象的bug
                    claims.update((sid, claim["claim_id"]) for claim in json.loads(path.read_text(encoding="utf8")).get("claims", [])
                                  if _claim_matches(claim, entity["type"], names))
        return {"pages_before": len(entities), "pages_after": len(entities) - int(merge),
                "source_count": len({sid for entity in entities for sid in entity["sources"]}),
                "claim_count": len(claims), "notes_count": notes}

    def preview(self, left_id: str, right_id: str, target_id: str, revision: int,
                fingerprint: str, reason: str = "") -> Dict[str, Any]:
        policy = self.policy()
        self._revision(policy, revision)
        inventory = self._inventory()
        left, right = inventory.get(left_id), inventory.get(right_id)
        if not left or not right or left_id == right_id or target_id not in {left_id, right_id}:
            raise GovernanceConflict("合并目标必须为当前存在的两个不同实体之一。")
        if left["type"] != right["type"]:
            raise ValueError("跨类型同名实体不能合并。")
        if hard_variant_conflict(left["name"], right["name"]):
            raise ValueError("检测到不同版本、变体或消融标记，禁止作为拼写别名合并。")
        if definition_context(left, right) == "ambiguous":
            raise GovernanceConflict("同一简称在来源论文中有不同的明确全称；请保留论文内指代并独立核对。")
        if fingerprint != pair_fingerprint(left, right):
            raise GovernanceConflict("名称、来源或证据发生变化，请重新预览。")
        proposal = {"action": "merge", "revision": revision, "left_id": left_id,
                    "right_id": right_id, "target_id": target_id, "reason": reason,
                    "snapshot": self._snapshot_id(inventory), "policy_digest": _digest(policy)}
        # Validate alias collisions during preview, not after confirmation.
        self._proposed(self._materialize(policy, inventory), inventory, proposal)
        warnings = ["仅统一实体身份；不同来源的论断、数值与审核状态仍逐条保留。",
                    "个人笔记复制到主页面的独立笔记区；原页面保留。撤销不会删除合并后新增或已复制的笔记。"]
        candidate = find_candidate(self.config, policy, pair_key(left_id, right_id)) or {}
        warnings.extend(candidate.get("warnings", []))
        return {"action": "merge", "preview_token": self._token(proposal), "revision": revision,
                "left": left, "right": right, "target": inventory[target_id],
                "impact": self._impact([left, right], True), "warnings": warnings,
                "requires_review": True, "model_requests": 0}

    def preview_alias(self, canonical_id: str, alias: str, revision: int, reason: str = "") -> Dict[str, Any]:
        policy = self.policy()
        self._revision(policy, revision)
        inventory = self._inventory()
        target = inventory.get(canonical_id)
        alias = alias.strip()
        if not target:
            raise GovernanceConflict("实体已变化，请刷新。")
        if not alias or not entity_match_key(alias) or len(alias) > 300:
            raise ValueError("别名必须为 1–300 个有效字符。")
        if hard_variant_conflict(target["name"], alias):
            raise ValueError("不同版本或变体不能登记为拼写别名。")
        if alias in target["aliases"]:
            raise ValueError("该名称已经是此实体的别名。")
        for other in inventory.values():
            if other["type"] == target["type"] and other["canonical_id"] != canonical_id and any(
                    entity_match_key(value) == entity_match_key(alias) for value in other["aliases"]):
                raise ValueError("该名称已属于另一实体，请通过候选审核合并，不可直接占用。")
        proposal = {"action": "alias", "revision": revision, "target_id": canonical_id, "alias": alias,
                    "reason": reason, "snapshot": self._snapshot_id(inventory), "policy_digest": _digest(policy)}
        self._proposed(self._materialize(policy, inventory), inventory, proposal)
        return {"action": "alias", "alias": alias, "preview_token": self._token(proposal),
                "revision": revision, "target": target, "impact": self._impact([target], False),
                "warnings": ["别名只作用于名称检索和页面归属，不修改原文或已审核论断。"],
                "requires_review": True, "model_requests": 0}

    def _proposed(self, policy: Dict[str, Any], inventory: Dict[str, Dict[str, Any]],
                  proposal: Dict[str, Any]) -> Dict[str, Any]:
        result = copy.deepcopy(policy)
        target = next(group for group in result["groups"] if group["canonical_id"] == proposal["target_id"])
        if proposal["action"] == "alias":
            target["aliases"] = list(dict.fromkeys([*target["aliases"], proposal["alias"]]))
        else:
            source_id = next(value for value in (proposal["left_id"], proposal["right_id"])
                             if value != proposal["target_id"])
            source = inventory[source_id]
            origin = next(group for group in result["groups"] if group["canonical_id"] == source_id)
            target["aliases"] = list(dict.fromkeys([*target["aliases"], *origin["aliases"], origin["name"]]))
            result["redirects"].append({"type": source["type"], "from_id": source_id,
                                        "to_id": target["canonical_id"], "from_page_id": source["wiki_page_id"],
                                        "from_path": source["path"]})
        return validate_entity_policy(result)

    @staticmethod
    def _undoable(policy: Dict[str, Any]) -> str:
        return next((item["id"] for item in reversed(policy["history"])
                     if item.get("action") != "undo" and not item.get("undone_by")), "")

    def _publish(self, current: Dict[str, Any], proposed: Dict[str, Any], action: str,
                 reason: str, fields: Dict[str, Any], compile_views: bool,
                 before_state: Dict[str, Any]) -> Dict[str, Any]:
        db = Database(self.config.db_path)
        connection = db.conn
        roots = [self.config.wiki_root, self.config.root / "data" / "claims", self.config.root / "data" / "compilation",
                 self.config.root / "data" / "extractions"]
        snapshot, captured = {}, False
        policy_before = self.path.read_bytes() if self.path.exists() else None
        try:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("SELECT id FROM ingest_jobs WHERE status IN ('PENDING','RUNNING','PAUSED') LIMIT 1").fetchone():
                raise GovernanceConflict("存在未结束的导入任务，请完成或取消任务后再修改实体身份。")
            if self.policy() != current:
                raise GovernanceConflict("治理规则在准备期间发生变化，请刷新。")
            if action == "separate":
                pairs = CompilationService(self.config, database=db).manifest().get("auto_merges", [])
                if not any(pair_key(r["from_id"], r["to_id"]) == fields["pair_id"] for r in pairs):
                    raise GovernanceConflict("自动合并记录在准备期间发生变化，请刷新。")
            snapshot = _snapshot(roots)
            captured = True
            claims_before = {path: json.loads(data) for path, data in snapshot.items()
                             if path.parent == self.config.root / "data" / "claims" and path.suffix == ".json"}
            immutable = _snapshot([self.config.root / "data" / "extractions"])
            operation_id = uuid.uuid4().hex
            proposed["revision"] = current["revision"] + 1
            entry = {"id": operation_id, "action": action, "at": datetime.now(timezone.utc).isoformat(),
                     "reason": reason.strip(), "before": before_state, **fields}
            proposed["history"].append(entry)
            proposed = validate_entity_policy(proposed)
            WikiManager._atomic_write(self.path, _json(proposed))
            db.conn = _TransactionConnection(connection)
            result = {"status": "applied", "revision": proposed["revision"], "operation_id": operation_id,
                      "action": action, "model_requests": 0}
            if compile_views:
                compilation = CompilationService(self.config, database=db).run()
                if compilation.get("status") != "succeeded":
                    raise GovernanceConflict("实体编译失败，所有修改已回滚：" + str(compilation.get("error") or compilation.get("diagnostics")))
                for path, bundle in claims_before.items():
                    replay = json.loads(path.read_text(encoding="utf-8"))
                    if replay != bundle:
                        raise GovernanceConflict("检测到事实或审核状态变化，实体修改已回滚。")
                if immutable != _snapshot([self.config.root / "data" / "extractions"]):
                    raise GovernanceConflict("原始抽取发生变化，实体修改已回滚。")
                result["index"] = db.rebuild(WikiManager(self.config.wiki_root))
                from ..app import _refresh_evidence_locators
                result["index"]["evidence_locators"] = _refresh_evidence_locators(self.config, db)
                result["graph"] = extract_graph(db, wiki_root=self.config.wiki_root)["stats"]
                result["compilation"] = compilation
            connection.commit()
            return result
        except Exception:
            connection.rollback()
            if captured:
                _restore(roots, snapshot)
                if policy_before is None:
                    self.path.unlink(missing_ok=True)
                else:
                    WikiManager._atomic_write(self.path, policy_before.decode("utf-8"))
            raise
        finally:
            db.conn = connection
            db.close()

    def commit(self, preview_token: str, confirm: bool, reason: str = "") -> Dict[str, Any]:
        if not confirm:
            raise ValueError("需要明确确认已核对实体定义与版本。")
        with self._lock:
            proposal = self._previews.pop(preview_token, None)
        if not proposal or proposal["expires"] <= time.monotonic():
            raise GovernanceConflict("预览已过期或已使用，请重新核对并预览。")
        current = self.policy()
        inventory = self._inventory()
        if (_digest(current) != proposal["policy_digest"] or
                self._snapshot_id(inventory) != proposal["snapshot"]):
            raise GovernanceConflict("资料、名称或审核依据发生变化，请重新预览。")
        anchored = self._materialize(current, inventory)
        proposed = self._proposed(anchored, inventory, proposal)
        fields = {key: proposal[key] for key in ("left_id", "right_id", "target_id", "alias") if key in proposal}
        fields["label"] = inventory[proposal["target_id"]]["display_name"]
        if proposal["action"] == "merge":
            old = next(inventory[value] for value in (proposal["left_id"], proposal["right_id"])
                       if value != proposal["target_id"])
            # Page row IDs are not entity identities: retain their historical
            # mapping even when undo recreates the row with a fresh integer ID.
            fields.update(from_id=old["canonical_id"], from_page_id=old["wiki_page_id"], from_path=old["path"])
        return self._publish(current, proposed, proposal["action"], reason or proposal["reason"], fields, True, _state(anchored))

    def reject(self, pair_id: str, revision: int, fingerprint: str, reason: str = "") -> Dict[str, Any]:
        current = self.policy()
        self._revision(current, revision)
        candidate = self.detail(pair_id)["candidate"]
        if candidate["fingerprint"] != fingerprint:
            raise GovernanceConflict("候选证据发生变化，请重新核对。")
        proposed = copy.deepcopy(current)
        proposed["decisions"][pair_id] = {"status": "rejected", "fingerprint": fingerprint, "reason": reason.strip()}
        return self._publish(current, proposed, "reject", reason, {"pair_id": pair_id,
                             "label": candidate["left"]["display_name"] + " / " + candidate["right"]["display_name"]}, False, _state(current))

    def separate_automatic(self, from_id: str, to_id: str, revision: int) -> Dict[str, Any]:
        current = self.policy()
        self._revision(current, revision)
        rows = CompilationService(self.config).manifest().get("auto_merges", [])
        row = next((r for r in rows if r["from_id"] == from_id and r["to_id"] == to_id), None)
        if row is None:
            raise GovernanceConflict("这两个实体的自动合并记录已变化，请刷新后再试。")
        key = pair_key(from_id, to_id)
        reason = "用户要求这两个实体保持独立。"
        proposed = copy.deepcopy(current)
        proposed["decisions"][key] = {"status": "rejected", "reason": reason, "keep_separate": True}
        fields = {key: row[key] for key in ("from_id", "from_page_id", "from_path") if key in row}
        fields.update(pair_id=key, label=row["from_name"] + " / " + row["to_name"])
        return self._publish(current, proposed, "separate", reason, fields, True, _state(current))

    def undo(self, operation_id: str, revision: int, confirm: bool, reason: str = "") -> Dict[str, Any]:
        if not confirm:
            raise ValueError("撤销需要明确确认。")
        current = self.policy()
        self._revision(current, revision)
        if operation_id != self._undoable(current):
            raise GovernanceConflict("只可撤销最近一项未撤销操作，请先处理其后的依赖操作。")
        operation = next(item for item in current["history"] if item["id"] == operation_id)
        proposed = copy.deepcopy(current)
        proposed.update(copy.deepcopy(operation["before"]))
        # Retain evidence of the operation; do not replace the corpus with an old snapshot.
        next(item for item in proposed["history"] if item["id"] == operation_id)["undone_by"] = "undo@" + str(revision + 1)
        return self._publish(current, proposed, "undo", reason, {"undoes": operation_id, "label": operation.get("label", "")},
                             operation["action"] in {"merge", "alias", "separate"}, _state(current))

    def redirect_page_id(self, old_page_id: int, database: Database) -> int:
        # Avoid reading the corpus manifest on the normal active-page path.
        if database.conn.execute("SELECT 1 FROM wiki_pages WHERE id=?", (old_page_id,)).fetchone():
            return old_page_id
        registry = load_entity_registry(self.config.root, wiki_root=self.config.wiki_root)
        redirect = next((item for item in registry.redirects if item.get("from_page_id") == old_page_id), None)
        if not redirect:
            redirect = next((item for item in reversed(self.policy()["history"])
                             if item.get("action") in {"merge", "separate"} and item.get("from_page_id") == old_page_id), None)
        if not redirect:
            return old_page_id
        target_id = registry.resolve_id(redirect["from_id"])
        row = database.conn.execute("SELECT id FROM wiki_pages WHERE stable_id=?", (target_id,)).fetchone()
        return int(row[0]) if row else old_page_id

    def redirect_graph_center(self, center: str, database: Database) -> str:
        registry = load_entity_registry(self.config.root, wiki_root=self.config.wiki_root)
        for redirect in registry.redirects:
            path = redirect.get("from_path", "")
            if not path:
                continue
            old = "research:" + hashlib.sha256(path.encode()).hexdigest()[:20]
            if center == old:
                target = registry.resolve_id(redirect["from_id"])
                page = database.conn.execute("SELECT path FROM wiki_pages WHERE stable_id=?", (target,)).fetchone()
                if page:
                    relative = Path(page["path"]).relative_to(self.config.root).as_posix()
                    return "research:" + hashlib.sha256(relative.encode()).hexdigest()[:20]
        return center
