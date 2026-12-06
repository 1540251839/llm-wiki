"""Explicit model review of locally anchored interpretations in the document reader."""
import json
import re

from fastapi import HTTPException, Request

from ..app import _atomic_write_text
from ..compilation import CompilationService
from ..llm.client import LLMClient
from ..verification.reading_details import review_batch


def register_reading_review_routes(app, config, ingest_lock):
    def inspect(source_id, generate):
        if not re.fullmatch("[0-9a-f]{64}", source_id):
            raise HTTPException(404, "找不到资料。")
        sources, inventory, _ = CompilationService(config)._sources(source_ids={source_id})
        if not sources:
            if not inventory:
                raise HTTPException(404, "找不到资料。")
            raise HTTPException(409, "原件或抽取身份未通过检查，请查看编译诊断。")
        src = sources[0]
        cache = config.root / "data" / "reading_reviews" / (source_id + ".json")
        try:
            previous = json.loads(cache.read_bytes())
        except (FileNotFoundError, ValueError, UnicodeError):
            previous = None
        llm = LLMClient({**config.llm, "max_retries": 0})
        try:
            result = review_batch(src.paper, src.document, llm, previous, generate=generate)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except (OSError, RuntimeError) as exc:
            raise HTTPException(502, "模型复核未完成，可以重试。") from exc
        saved = {k: result[k] for k in ("source_id", "policy", "model", "provider", "decisions", "equivalent_pairs")}
        if generate and saved != previous:
            _atomic_write_text(cache, json.dumps(saved, ensure_ascii=False, sort_keys=True))
        return {k: v for k, v in result.items() if k != "decisions"}

    @app.get("/api/documents/{source_id}/reading-reviews")
    def list_reviews(source_id: str):
        return inspect(source_id, False)

    @app.post("/api/documents/{source_id}/reading-reviews")
    def run_reviews(source_id: str, request: Request):
        from .app import _check_local_settings_write
        _check_local_settings_write(request)
        if not ingest_lock.acquire(blocking=False):
            raise HTTPException(409, "资料库正在更新，请稍后重试。")
        try:
            return inspect(source_id, True)
        finally:
            ingest_lock.release()
