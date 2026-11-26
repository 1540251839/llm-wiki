"""Read-only previews of indexed, source-verified retrieval chunks."""
import re
from pathlib import Path

from fastapi import HTTPException, Query

from ..index.database import Database


def register_chunk_routes(app, config):
    @app.get("/api/documents/{source_id}/chunks")
    def preview(source_id: str, limit: int = Query(8, ge=1, le=20), offset: int = Query(0, ge=0, le=2**63 - 1)):
        if config.retrieval.get("diagnostics", True) is not True:
            raise HTTPException(404, "分块诊断未启用。")
        if not re.fullmatch(r"[0-9a-f]{64}", source_id):
            raise HTTPException(404, "未找到该资料。")
        db = Database(config.db_path, readonly=True)
        try:
            db.conn.execute("BEGIN")
            paper, source = db.get_paper(source_id), db.get_source(source_id)
            if not source or source.get("deleted_at") or not paper or paper["status"] == "DELETED":
                raise HTTPException(404, "未找到该资料。")
            path = Path(source["raw_path"]).resolve()
            if not path.is_relative_to((config.root / "raw" / "papers").resolve()) or not path.is_file():
                raise HTTPException(409, "资料原件不可用。")
            return {**db.preview_source_chunks(source_id, limit, offset),
                    "pagination": "physical" if path.suffix.lower() == ".pdf" else "logical"}
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        finally:
            db.close()
