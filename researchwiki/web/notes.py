"""Local research note endpoints; notes are never indexed as verified facts."""
from __future__ import annotations

import re
from threading import RLock
from typing import Annotated, Any, Literal, Optional

from fastapi import HTTPException, Query
from pydantic import BaseModel, Field

from ..index.database import Database
from ..notes import MAX_NOTE_REFS, count_notes, create_note, delete_note, get_note, list_notes, update_note, wiki_note_redirects


WikiPageKey = Annotated[str, Field(pattern=r"^(paper:[0-9a-f]{64}|(method|dataset|topic):[0-9a-f]{16})$")]


NoteKind = Literal["literature_fact", "interpretation", "hypothesis", "experiment_proposal"]


class NoteCreate(BaseModel):
    note_kind: NoteKind = "interpretation"
    selected_only: bool = False
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=40000)
    research_mode: Literal["normal","deep"] = "normal"
    origin: Literal["human", "ai"] = "human"
    question: str = Field(default="", max_length=4000)
    citations: list[dict[str, Any]] = Field(default_factory=list, max_length=MAX_NOTE_REFS)
    wiki_page_keys: list[WikiPageKey] = Field(default_factory=list, max_length=100)


class NoteUpdate(BaseModel):
    note_kind: Optional[NoteKind] = None
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    content: Optional[str] = Field(default=None, min_length=1, max_length=40000)
    wiki_page_keys: Optional[list[WikiPageKey]] = Field(default=None, max_length=100)


class SuggestionRequest(BaseModel):
    entity_id: WikiPageKey


class SuggestionConfirmation(BaseModel):
    confirm: bool = False


def register_note_routes(app, config, ingest_lock):
    from ..note_suggestions import accept, propose
    note_lock = RLock()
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
            page_id = app.state.entity_governance.redirect_page_id(page_id, db)
            page = db.conn.execute("SELECT stable_id FROM wiki_pages WHERE id=?", (page_id,)).fetchone()
            if page is None:
                raise HTTPException(404, "Wiki 页面不存在")
            key = page["stable_id"]
            if not key:
                return {"stable_id": None, "items": [], "total": 0}
            redirects = {} if key.startswith("paper:") else wiki_note_redirects(config)
            total = count_notes(db, stable_id=key, redirects=redirects)
            return {"stable_id": key, "items": list_notes(db, limit, stable_id=key, offset=offset, redirects=redirects), "total": total}
        finally:
            db.close()

    @app.get("/api/research-notes")
    def notes(limit: int = Query(default=100, ge=1, le=200), offset: int = Query(default=0, ge=0),
              q: str = Query(default="", max_length=300), kind: Optional[NoteKind] = None):
        db = Database(config.db_path)
        try:
            db.conn.execute("BEGIN")
            items = list_notes(db, limit, offset=offset, query=q, kind=kind)
            return {"items": items, "total": count_notes(db, query=q, kind=kind)}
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
            note = get_note(db, note_id, redirects=wiki_note_redirects(config))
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
                with note_lock:
                    note = update_note(db, note_id, **payload.model_dump(), redirects=wiki_note_redirects(config))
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
            with note_lock:
                removed = delete_note(db, note_id)
            if not removed:
                raise HTTPException(404, "研究笔记不存在")
            return {"deleted": True, "id": note_id}
        finally:
            db.close()

    @app.post("/api/research-notes/{note_id}/wiki-suggestions")
    def suggest(note_id: str, payload: SuggestionRequest):
        valid_id(note_id)
        db = Database(config.db_path)
        try:
            with note_lock:
                return {"items": propose(db, config, note_id, payload.entity_id)}
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        finally:
            db.close()

    @app.post("/api/research-notes/{note_id}/wiki-suggestions/{suggestion_id}/confirm")
    def confirm_suggestion(note_id: str, suggestion_id: str, payload: SuggestionConfirmation):
        valid_id(note_id)
        if not payload.confirm:
            raise HTTPException(400, "请核对陈述及原文后确认这条建议")
        if not ingest_lock.acquire(blocking=False):
            raise HTTPException(409, "当前导入或编译正在运行，请稍后重试")
        try:
            db = Database(config.db_path)
            try:
                with note_lock:
                    return accept(db, config, note_id, suggestion_id)
            finally:
                db.close()
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        finally:
            ingest_lock.release()
