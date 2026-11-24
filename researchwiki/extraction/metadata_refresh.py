"""Offline, atomic bibliography-only repair of already imported sources.

This is not an extraction retry. Source text, claims, human decisions, model
checkpoints and document/job statuses are deliberately outside its write scope.
"""
from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from ..compilation import CompilationService
from ..config import Config
from ..graph import extract_graph
from ..index.database import Database
from ..models import StructuredPaper
from ..parsing.pdf import parse_file
from ..parsing.registry import parse_for_paper, document_parser_identity
from ..verification.claims import VERIFIER_VERSION, content_digest, verify_paper
from ..wiki.manager import WikiManager
from .bibliography import extract_bibliography
from .catalog import catalog_bibliography


def _source_hash(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def _extraction_digest(payload: Dict[str, Any]) -> str:
    # Keep exactly the verifier's identity, including the generation revision.
    serial = StructuredPaper.from_dict(payload).to_dict()
    serial.pop("source_path", None)
    metadata = dict(serial.get("extraction_meta") or {})
    for name in ("elapsed_ms", "completed_chunk_count", "cached_chunk_count"):
        metadata.pop(name, None)
    serial["extraction_meta"] = metadata
    return content_digest(serial)


def _without_bibliography(payload: Dict[str, Any]) -> Dict[str, Any]:
    result = copy.deepcopy(payload)
    for name in ("title", "authors", "year"):
        result.pop(name, None)
    metadata = result.setdefault("extraction_meta", {})
    if isinstance(metadata, dict):
        metadata.pop("bibliographic", None)
    quality = result.setdefault("quality", {})
    if isinstance(quality, dict):
        quality.pop("missing_metadata", None)
        quality["issues"] = [item for item in quality.get("issues", []) if not isinstance(item, dict)
                             or item.get("code") not in {"missing_metadata", "bibliographic_year_conflict"}]
    return result


def _repair_quality(payload: Dict[str, Any]) -> None:
    quality = copy.deepcopy(payload.get("quality") or {})
    missing = [name for name in ("authors", "year", "abstract", "keywords") if not payload.get(name)]
    quality["missing_metadata"] = missing
    year = payload["extraction_meta"]["bibliographic"]["year"]
    quality["issues"] = [item for item in quality.get("issues", []) if not isinstance(item, dict)
                         or item.get("code") not in {"missing_metadata", "bibliographic_year_conflict"}]
    if year.get("status") == "conflict":
        quality["issues"].append({"code": "bibliographic_year_conflict", "severity": "warning",
                                  "message": "原文出现相同优先级但不同的出版年份，暂不选择；请核对著录候选及其原文位置。"})
    if missing:
        quality["issues"].append({"code": "missing_metadata", "severity": "warning",
                                 "message": "基础资料缺少字段（" + ", ".join(missing)
                                            + "）；保持为空，未调用模型补造。"})
    payload["quality"] = quality


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


class _TransactionConnection:
    """Keep existing index helpers' internal commits inside one outer repair."""

    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

    def __getattr__(self, name: str) -> Any:
        return getattr(self.connection, name)

    def execute(self, statement: str, *args: Any) -> sqlite3.Cursor:
        # Graph replacement opens its own immediate transaction; the repair
        # already holds that same writer lock and owns the rollback boundary.
        if statement.strip().upper() in {"BEGIN", "BEGIN IMMEDIATE", "BEGIN TRANSACTION"} and self.connection.in_transaction:
            return self.connection.execute("SELECT 1")
        return self.connection.execute(statement, *args)

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        # The outer repair handles rollback and file restoration together.
        pass

    def __enter__(self) -> "_TransactionConnection":
        return self

    def __exit__(self, *_args: Any) -> bool:
        return False


def _read_records(config: Config, source_ids: Optional[Iterable[str]]) -> list[Dict[str, Any]]:
    if not config.db_path.is_file():
        raise FileNotFoundError("资料库不存在，请先初始化项目。")
    connection = sqlite3.connect(config.db_path.resolve().as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        records = [dict(row) for row in connection.execute(
            "SELECT p.* FROM papers p LEFT JOIN sources s ON s.id=p.id "
            "WHERE p.status<>'DELETED' AND COALESCE(s.deleted_at,'')='' ORDER BY p.id")]
    finally:
        connection.close()
    if source_ids is not None:
        requested = {source_ids} if isinstance(source_ids, str) else set(source_ids)
        missing = requested - {record["id"] for record in records}
        if missing:
            raise ValueError("资料不存在或已删除：" + ", ".join(sorted(missing)))
        records = [record for record in records if record["id"] in requested]
    return records


def _old_fields(record: Dict[str, Any]) -> Dict[str, Any]:
    authors = json.loads(record.get("authors") or "[]")
    return {"title": record["title"], "authors": authors, "year": record.get("year")}


def _claim_invariants(bundle: Dict[str, Any]) -> Dict[str, Any]:
    # Entity paper labels may follow a corrected title, but factual content and
    # review decisions cannot change during a bibliography-only operation.
    claims = {}
    for claim in bundle.get("claims", []):
        evidence = claim.get("evidence") or {}
        claims[claim["claim_id"]] = {
            "statement": claim.get("statement"), "claim_type": claim.get("claim_type"),
            "attributes": claim.get("attributes"), "correction": claim.get("correction"),
            "evidence": {name: evidence.get(name) for name in (
                "source_id", "quote", "evidence_text", "page_number", "page", "char_start", "char_end",
                "locator", "paragraph", "located", "match")},
            "status": (claim.get("verification") or {}).get("status"),
            "method": (claim.get("verification") or {}).get("method"),
        }
    return {"claims": claims, "audit": bundle.get("audit", [])}


def _snapshot(roots: Iterable[Path]) -> Dict[Path, bytes]:
    return {path: path.read_bytes() for root in roots if root.exists()
            for path in root.rglob("*") if path.is_file()}


def _restore(roots: Iterable[Path], before: Dict[Path, bytes]) -> None:
    for root in roots:
        if root.exists():
            for path in root.rglob("*"):
                if path.is_file() and path not in before:
                    path.unlink()
    for path, content in before.items():
        if not path.exists() or path.read_bytes() != content:
            WikiManager._atomic_write(path, content.decode("utf-8"))


def refresh_bibliography(config: Config, source_ids: Optional[Iterable[str]] = None,
                         apply: bool = False) -> Dict[str, Any]:
    """Preview or apply verified offline author/year/title repairs.

    Apply refuses any pending/running/paused ingestion. It never creates an
    extraction for a failed document, promotes a document status, calls a model,
    or alters a checkpoint. Failed publication restores files and rolls back DB.
    """
    records = _read_records(config, source_ids)
    plans, items = [], []
    for record in records:
        source_id = str(record["id"])
        raw_name = str(record.get("raw_path") or record.get("source_path") or "")
        raw = Path(raw_name)
        if not raw.is_absolute():
            raw = config.root / raw
        if not raw_name or not raw.is_file():
            raise ValueError("原始资料不存在，不能修正著录：" + source_id)
        if _source_hash(raw) != source_id:
            raise ValueError("原始资料哈希不符，不能修正著录：" + source_id)
        cache = config.root / "data" / "extractions" / (source_id + ".json")
        cached_payload = json.loads(cache.read_text(encoding="utf-8")) if cache.is_file() else None
        if cached_payload is not None and (not isinstance(cached_payload, dict) or cached_payload.get("source_hash") != source_id):
            raise ValueError("抽取缓存来源不符，不能修正著录：" + source_id)
        document = (parse_for_paper(raw, StructuredPaper.from_dict(cached_payload))
                    if cached_payload is not None else parse_file(raw))
        source_bibliography = extract_bibliography(document, source_path=raw)
        bibliography = catalog_bibliography(config.root, source_id, source_bibliography)
        old = _old_fields(record)
        new = {"title": bibliography.get("title") or old["title"],
               "authors": bibliography.get("authors") or [], "year": bibliography.get("year")}
        cache = config.root / "data" / "extractions" / (source_id + ".json")
        claim_path = config.root / "data" / "claims" / (source_id + ".json")
        sidecar_path = config.root / "data" / "bibliography" / (source_id + ".json")
        sidecar = {"source_id": source_id, "source_hash": source_id, **document_parser_identity(document), **new,
                   "provenance": bibliography["provenance"]}
        original_sidecar = None
        if sidecar_path.is_file():
            original_sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
            if (not isinstance(original_sidecar, dict) or original_sidecar.get("source_id") != source_id
                    or original_sidecar.get("source_hash") != source_id):
                raise ValueError("离线著录记录来源不符，不能修正：" + source_id)
        original, updated, claim_bundle, migrated = None, None, None, None
        if cache.is_file():
            original = cached_payload
            if not isinstance(original, dict) or original.get("source_hash") != source_id:
                raise ValueError("抽取缓存来源不符，不能修正著录：" + source_id)
            updated = copy.deepcopy(original)
            updated.update(new)
            updated.setdefault("extraction_meta", {})["bibliographic"] = bibliography["provenance"]
            _repair_quality(updated)
            if _without_bibliography(original) != _without_bibliography(updated):
                raise ValueError("著录修复意外改变研究抽取内容：" + source_id)
            if claim_path.is_file():
                claim_bundle = json.loads(claim_path.read_text(encoding="utf-8"))
                if (not isinstance(claim_bundle, dict) or claim_bundle.get("source_id") != source_id
                        or claim_bundle.get("source_hash") != source_id
                        or claim_bundle.get("verifier_version") != VERIFIER_VERSION
                        or claim_bundle.get("extraction_digest") != _extraction_digest(original)):
                    raise ValueError("旧论断缓存与原抽取身份不一致，禁止继承审核：" + source_id)
                verified = verify_paper(StructuredPaper.from_dict(original), document, source_id,
                                        existing=claim_bundle)
                if _claim_invariants(verified) != _claim_invariants(claim_bundle):
                    raise ValueError("旧论断不能按原证据重放，著录修复已停止：" + source_id)
                migrated = copy.deepcopy(claim_bundle)
                migrated["extraction_digest"] = _extraction_digest(updated)
        sidecar_changed = sidecar != original_sidecar
        cache_changed = updated is not None and updated != original
        changed = old != new or cache_changed or sidecar_changed
        items.append({"source_id": source_id, "status": record["status"], "cache_exists": original is not None,
                      "old": old, "new": new, "provenance": bibliography["provenance"], "changed": changed,
                      "sidecar_changed": sidecar_changed})
        plans.append({"record": record, "raw": raw, "cache": cache, "original": original, "updated": updated,
                      "claim_path": claim_path, "claims": claim_bundle, "migrated": migrated,
                      "sidecar_path": sidecar_path, "sidecar": sidecar, "original_sidecar": original_sidecar,
                      "new": new, "old": old, "cache_changed": cache_changed, "changed": changed,
                      "source_bibliography": source_bibliography, "bibliography": bibliography})
    result: Dict[str, Any] = {"status": "preview", "source_count": len(items),
                              "changed_count": sum(item["changed"] for item in items), "items": items,
                              "model_requests": 0}
    if not apply:
        return result
    database = Database(config.db_path)
    actual_connection = database.conn
    roots = [config.wiki_root, config.root / "data" / "claims", config.root / "data" / "compilation",
             config.root / "data" / "bibliography"]
    before: Dict[Path, bytes] = {}
    cache_before: Dict[Path, bytes] = {}
    snapshot_taken = False
    try:
        actual_connection.execute("BEGIN IMMEDIATE")
        active = actual_connection.execute(
            "SELECT id FROM ingest_jobs WHERE status IN ('PENDING','RUNNING','PAUSED') LIMIT 1").fetchone()
        if active:
            raise RuntimeError("存在未结束的导入任务，请等待完成后再修正著录。")
        # Refuse stale previews/caches or concurrently changed metadata.
        for plan in plans:
            record = plan["record"]
            current = actual_connection.execute("SELECT * FROM papers WHERE id=?", (record["id"],)).fetchone()
            if not current or dict(current) != record or _source_hash(plan["raw"]) != record["id"]:
                raise RuntimeError("资料在著录准备期间发生变化，未应用修正。")
            if catalog_bibliography(config.root, record["id"], plan["source_bibliography"]) != plan["bibliography"]:
                raise RuntimeError("出版方著录在准备期间发生变化，未应用修正。")
            if plan["original"] is not None and json.loads(plan["cache"].read_text(encoding="utf-8")) != plan["original"]:
                raise RuntimeError("抽取缓存在著录准备期间发生变化，未应用修正。")
            if plan["claims"] is not None and json.loads(plan["claim_path"].read_text(encoding="utf-8")) != plan["claims"]:
                raise RuntimeError("审核缓存在著录准备期间发生变化，未应用修正。")
            current_sidecar = (json.loads(plan["sidecar_path"].read_text(encoding="utf-8"))
                               if plan["sidecar_path"].is_file() else None)
            if current_sidecar != plan["original_sidecar"]:
                raise RuntimeError("离线著录记录在准备期间发生变化，未应用修正。")
        changed_plans = [plan for plan in plans if plan["changed"]]
        if not changed_plans:
            actual_connection.rollback()
            result["status"] = "unchanged"
            return result
        before = _snapshot(roots)
        snapshot_taken = True
        cache_before = {plan["cache"]: plan["cache"].read_bytes() for plan in changed_plans
                        if plan["cache_changed"]}
        database.conn = _TransactionConnection(actual_connection)
        for plan in changed_plans:
            fields = plan["new"]
            if plan["old"] != fields:
                actual_connection.execute("UPDATE papers SET title=?,authors=?,year=?,updated_at=datetime('now') WHERE id=?",
                                          (fields["title"], json.dumps(fields["authors"], ensure_ascii=False),
                                           fields["year"], plan["record"]["id"]))
            if plan["cache_changed"]:
                WikiManager._atomic_write(plan["cache"], _json(plan["updated"]))
            if plan["cache_changed"] and plan["migrated"] is not None:
                WikiManager._atomic_write(plan["claim_path"], _json(plan["migrated"]))
            # This record is discovery metadata, never an extraction/claim cache
            # or a compiled fact. Failed sources retain useful date provenance.
            WikiManager._atomic_write(plan["sidecar_path"], _json(plan["sidecar"]))
        if any(plan["cache_changed"] for plan in changed_plans):
            compilation = CompilationService(config, database=database).run()
            if compilation.get("status") != "succeeded":
                raise RuntimeError("著录修正的 Wiki 编译失败：" + str(compilation.get("error") or compilation.get("diagnostics")))
            for plan in changed_plans:
                if plan["claims"] is not None:
                    replayed = json.loads(plan["claim_path"].read_text(encoding="utf-8"))
                    if _claim_invariants(replayed) != _claim_invariants(plan["claims"]):
                        raise RuntimeError("著录编译意外改变了事实或审核，全部修正已撤销。")
            wiki = WikiManager(config.wiki_root)
            result["index"] = database.rebuild(wiki)
            # The standard locator refresh verifies migrated identities without
            # persisting or generating claims and retains current raw offsets.
            from ..app import _refresh_evidence_locators
            result["index"]["evidence_locators"] = _refresh_evidence_locators(config, database)
            result["graph"] = extract_graph(database, wiki_root=config.wiki_root)["stats"]
            result["compilation"] = compilation
        actual_connection.commit()
        result["status"] = "applied"
        return result
    except Exception:
        actual_connection.rollback()
        if snapshot_taken:
            _restore(roots, before)
            for path, content in cache_before.items():
                if path.read_bytes() != content:
                    WikiManager._atomic_write(path, content.decode("utf-8"))
        raise
    finally:
        database.conn = actual_connection
        database.close()
