"""Local research note endpoints; notes are never indexed as verified facts."""
from __future__ import annotations

import re
from typing import Annotated, Any, Literal, Optional

from fastapi import HTTPException, Query
from pydantic import BaseModel, Field

from ..index.database import Database
from ..notes import create_note, delete_note, get_note, list_notes, update_note


WikiPageKey = Annotated[str, Field(pattern=r"^(paper:[0-9a-f]{64}|(method|dataset|topic):[0-9a-f]{16})$")]


class NoteCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=40000)
    research_mode: Literal["normal","deep"] = "normal"
    origin: Literal["human", "ai"] = "human"
    question: str = Field(default="", max_length=4000)
    citations: list[dict[str, Any]] = Field(default_factory=list, max_length=30)
    wiki_page_keys: list[WikiPageKey] = Field(default_factory=list, max_length=100)


class NoteUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    content: Optional[str] = Field(default=None, min_length=1, max_length=40000)
    wiki_page_keys: Optional[list[WikiPageKey]] = Field(default=None, max_length=100)


def register_note_routes(app, config):
    def valid_id(note_id):
        if not re.fullmatch(r"[0-9a-f]{32}", note_id):
            raise HTTPException(404, "研究笔记不存在")

    @app.get("/api/wiki/pages/{page_id}/research-notes")
    def page_notes(page_id: int, limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0)):
        db = Database(config.db_path)
        try:
            # The index may rebuild concurrently. Resolve the current identity,
            # count and list against one snapshot.
            db.conn.execute("BEGIN")
            page = db.conn.execute("SELECT stable_id FROM wiki_pages WHERE id=?", (page_id,)).fetchone()
            if page is None:
                raise HTTPException(404, "Wiki 页面不存在")
            key = page["stable_id"]
            if not key:
                return {"stable_id": None, "items": [], "total": 0}
            total = db.conn.execute("SELECT count(*) FROM research_note_pages WHERE stable_id=?", (key,)).fetchone()[0]
            return {"stable_id": key, "items": list_notes(db, limit, stable_id=key, offset=offset), "total": total}
        finally:
            db.close()

    @app.get("/api/research-notes")
    def notes(limit: int = Query(default=100, ge=1, le=200)):
        db = Database(config.db_path)
        try:
            db.conn.execute("BEGIN")
            items = list_notes(db, limit)
            return {"items": items, "total": db.conn.execute("SELECT count(*) FROM research_notes").fetchone()[0]}
        finally:
            db.close()

    @app.get("/api/research-notes/{note_id}")
    def read_note(note_id: str):
        valid_id(note_id)
        db = Database(config.db_path)
        try:
            # Return the note, its current links and its evidence availability
            # from the same revision if another editor is saving concurrently.
            db.conn.execute("BEGIN")
            note = get_note(db, note_id)
            if note is None:
                raise HTTPException(404, "研究笔记不存在")
            # A saved locator may become stale after deletion or source repair.
            for ref in note["evidence_refs"]:
                source = db.get_source(ref["source_id"])
                paper = db.get_paper(ref["source_id"])
                ref["source_available"] = bool(source and not source.get("deleted_at") and
                                               paper and paper.get("status") != "DELETED")
            return note
        finally:
            db.close()

    @app.post("/api/research-notes", status_code=201)
    def save_note(payload: NoteCreate):
        db = Database(config.db_path)
        try:
            try:
                return create_note(db, config, **payload.model_dump())
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        finally:
            db.close()

    @app.patch("/api/research-notes/{note_id}")
    def revise_note(note_id: str, payload: NoteUpdate):
        valid_id(note_id)
        db = Database(config.db_path)
        try:
            try:
                note = update_note(db, note_id, **payload.model_dump())
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            if note is None:
                raise HTTPException(404, "研究笔记不存在")
            return note
        finally:
            db.close()

    @app.delete("/api/research-notes/{note_id}")
    def remove_note(note_id: str):
        valid_id(note_id)
        db = Database(config.db_path)
        try:
            if not delete_note(db, note_id):
                raise HTTPException(404, "研究笔记不存在")
            return {"deleted": True, "id": note_id}
        finally:
            db.close()
