"""A separately generated structure view bound to the paper's indexed original."""
import hashlib
import json
import re
from pathlib import Path

from fastapi import HTTPException, Query

from ..app import _atomic_write_text
from ..index.database import Database
from ..models import StructuredPaper
from ..parsing import docling_adapter as docling
from ..parsing.registry import parse_for_paper


def _source_pdf(config, sid):
    if not re.fullmatch(r"[0-9a-f]{64}", sid):
        raise HTTPException(404, "找不到 PDF 原件。")
    db = Database(config.db_path)
    try:
        paper = db.get_paper(sid)
    finally:
        db.close()
    if not paper or paper.get("status") == "DELETED":
        raise HTTPException(404, "找不到 PDF 原件。")
    path = Path(paper.get("raw_path") or "").resolve()
    if path.suffix.lower() != ".pdf":
        raise HTTPException(422, "Docling 结构预览需要 PDF 原件。")
    if not path.is_file() or not path.is_relative_to((config.root / "raw" / "papers").resolve()):
        raise HTTPException(409, "无法核对 PDF 原件。")
    return path


def _verified_pages(path, root, sid):
    try:
        content = path.read_bytes()
        if hashlib.sha256(content).hexdigest() != sid:
            raise ValueError("source hash")
        extracted = json.loads((root / "data" / "extractions" / (sid + ".json")).read_bytes())
        if extracted["source_hash"] != sid:
            raise ValueError("extraction identity")
        native = parse_for_paper(path, StructuredPaper.from_dict(extracted))
        if hashlib.sha256(path.read_bytes()).hexdigest() != sid:
            raise ValueError("source changed")
    except (OSError, KeyError, ValueError, RuntimeError, TypeError):
        raise HTTPException(409, "原件或历史解析器无法核对，增强定位暂不可用。") from None
    return content, native


def _load_cache(cache, native, sid):
    try:
        stored = json.loads(cache.read_bytes())
        packed = stored["payload"]
        if hashlib.sha256(packed.encode()).hexdigest() != stored["digest"]:
            return None
        overlay = json.loads(packed)
        digests = [hashlib.sha256(p.text.encode()).hexdigest() for p in native.pages]
        if (overlay["schema"] == docling.SCHEMA and overlay["source_id"] == sid
                and overlay["parser_id"] == native.parser_id and overlay["parser_version"] == native.parser_version
                and overlay["page_digests"] == digests):
            return overlay
    except (OSError, KeyError, TypeError, AttributeError, ValueError):
        pass
    return None


def register_structure_routes(app, config, ingest_lock):
    def inspect(sid, offset, limit, *, generate=False):
        path = _source_pdf(config, sid)
        settings = config.parser.get("docling") or {}
        enabled = isinstance(settings, dict) and settings.get("enabled") is True
        status = {"source_id": sid, "enabled": enabled, "available": False, "items": []}
        if not enabled:
            if generate:
                raise HTTPException(409, "Docling 结构预览尚未启用。")
            return status
        cache = config.root / "data" / "docling_structure" / (sid + ".json")
        artifacts = settings.get("artifacts_path") or ""
        mode = "standard" if artifacts else "native"
        version = docling.docling_version()
        status.update(configured_mode=mode, installed=bool(version))
        if not cache.is_file() and not generate:
            return status
        content, native = _verified_pages(path, config.root, sid)
        if generate:
            if artifacts:
                if not isinstance(artifacts, str):
                    raise HTTPException(422, "请在配置文件中填写 Docling 本地模型目录。")
                artifacts = (config.root / Path(artifacts).expanduser()).resolve()
            try:
                items = docling.convert_pdf(content, artifacts)
            except docling.StructureUnavailable as exc:
                raise HTTPException(503, str(exc)) from None
            overlay = docling.aligned_structure(items, native, sid, version, mode)
            packed = json.dumps(overlay, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            _atomic_write_text(cache, json.dumps({"digest": hashlib.sha256(packed.encode()).hexdigest(),
                                                 "payload": packed}, ensure_ascii=False))
        else:
            overlay = _load_cache(cache, native, sid)
            if overlay is None:
                return {**status, "stale": True}
        page_items = overlay["items"][offset:offset + limit]
        return {**status, "available": True, "parser_id": native.parser_id, "parser_version": native.parser_version,
                "mode": overlay["mode"], "enhancer_version": overlay["enhancer_version"], "items": page_items,
                "counts": overlay["counts"], "total": len(overlay["items"]), "offset": offset}

    @app.get("/api/documents/{source_id}/structure")
    def structure(source_id: str, offset: int = Query(0, ge=0), limit: int = Query(40, ge=1, le=200)):
        return inspect(source_id, offset, limit)

    @app.post("/api/documents/{source_id}/structure")
    def generate_structure(source_id: str, offset: int = Query(0, ge=0), limit: int = Query(40, ge=1, le=200)):
        if not ingest_lock.acquire(blocking=False):
            raise HTTPException(409, "当前有资料任务正在运行，请稍后重试。")
        try:
            return inspect(source_id, offset, limit, generate=True)
        finally:
            ingest_lock.release()
