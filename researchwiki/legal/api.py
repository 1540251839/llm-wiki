"""Opt-in router attached to the existing ResearchWiki FastAPI application.

All routes require a server-configured bearer token. This is a loopback development
prototype, NOT production RBAC, and must not be exposed to untrusted networks.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Callable, Literal, Optional

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, UploadFile
from pydantic import Field, ValidationError

from .ingestion.legal_document_parser import parse_registered_document
from .query.intent_router import analyze
from .schema import Contract, LegalMetadata, Procedure
from .store import LegalStore
from .wiki.procedure_pages import render_law, render_procedure

_MAX_BYTES = 10 * 1024 * 1024


class QueryRequest(Contract):
    query: str = Field(min_length=1, max_length=12000)
    as_of: Optional[date] = None


class ReviewRequest(Contract):
    law_version_id: str
    decision: Literal["approved", "rejected", "needs_review"]
    reason: str = Field(min_length=1, max_length=4000)
    verified_source: bool = False


def create_router(root: Path, *, database_factory=None, parse_file: Optional[Callable] = None,
                  parser_check: Optional[Callable] = None, token: Optional[str] = None,
                  db_path: Optional[Path] = None) -> APIRouter:
    root = Path(root).resolve()
    if database_factory is None:
        from ..index.database import Database
        database_factory = Database
    if db_path is None:
        from ..config import load_config
        db_path = load_config(root).db_path
    if parse_file is None:
        from ..parsing.registry import parse_document
        parse_file = parse_document
    if parser_check is None:
        from ..parsing.registry import parser_for_path
        def parser_check(path, name, version):
            try:
                adapter = parser_for_path(path, name)
                return adapter.name == name and adapter.version == version
            except ValueError:
                return False
    expected_token = token if token is not None else os.environ.get("RESEARCHWIKI_LEGAL_API_TOKEN", "")

    def authorize(authorization: Optional[str] = Header(default=None)):
        if len(expected_token) < 24:
            raise HTTPException(503, "Legal API disabled: configure a token of at least 24 characters")
        supplied = (authorization or "").removeprefix("Bearer ")
        if not authorization or not authorization.startswith("Bearer ") or not secrets.compare_digest(supplied.encode("utf-8"), expected_token.encode("utf-8")):
            raise HTTPException(401, "Invalid legal API token", headers={"WWW-Authenticate": "Bearer"})

    router = APIRouter(prefix="/api/v1/legal", tags=["legal-foundation"], dependencies=[Depends(authorize)])

    @contextmanager
    def store():
        db = database_factory(db_path)
        try:
            def accessible_source(path, name, version):
                try:
                    source_id = hashlib.sha256(path.read_bytes()).hexdigest()
                    registered = db.get_source(source_id)
                    return bool(registered and not registered.get("deleted_at") and parser_check(path, name, version))
                except OSError:
                    return False
            yield db, LegalStore(db.conn, accessible_source)
        finally:
            db.close()

    @router.get("/capabilities")
    def capabilities():
        return {"design": "1.1", "stage": "foundation", "planner": "rules",
                "implemented": ["law_upload", "version_review", "article_exact", "law_wiki_preview", "procedure_wiki_preview", "intent_plan"],
                "not_implemented": ["graph_retrieval", "case_ranking", "legal_dense_index", "llm_qa", "production_rbac"]}

    @router.post("/query/analyze")
    def analyze_query(request: QueryRequest):
        try:
            return analyze(request.query, as_of=request.as_of)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.post("/ingest")
    async def ingest(file: UploadFile = File(...), metadata: str = Form(...)):
        suffix = Path(file.filename or "").suffix.lower()
        if suffix not in {".txt", ".md", ".markdown", ".docx", ".pdf"}:
            raise HTTPException(415, "Unsupported document type")
        if len(metadata) > 16000:
            raise HTTPException(413, "Metadata exceeds 16000 characters")
        try:
            meta = LegalMetadata.model_validate_json(metadata)
        except (ValueError, ValidationError) as exc:
            raise HTTPException(422, "Invalid legal metadata") from exc
        content = await file.read(_MAX_BYTES + 1)
        await file.close()
        if not content or len(content) > _MAX_BYTES:
            raise HTTPException(413, "Empty upload or document exceeds 10 MiB")
        source_id = hashlib.sha256(content).hexdigest()
        directory = root / "raw" / "legal"
        directory.mkdir(parents=True, exist_ok=True)
        raw = directory / (source_id + suffix)
        try:
            with raw.open("xb") as handle:
                handle.write(content)
        except FileExistsError:
            if raw.read_bytes() != content:
                raise HTTPException(409, "Immutable source collision")
        # Reuse the registered parser. File names and source URLs never select executable code.
        try:
            document = parse_file(raw)
            parsed = parse_registered_document(document, meta, source_id)
            with store() as (db, legal):
                existing = db.get_source(source_id)
                if existing and existing.get("deleted_at"):
                    raise ValueError("source was deleted; explicit restoration is required")
                if existing:
                    # Do not overwrite an existing paper's immutable source registration.
                    registered_path = Path(existing.get("raw_path") or "")
                    if not registered_path.is_absolute():
                        registered_path = root / registered_path
                    if not registered_path.is_file() or hashlib.sha256(registered_path.read_bytes()).hexdigest() != source_id:
                        raise ValueError("existing source registration is unavailable")
                if not existing:
                    db.register_source(source_id, file.filename or (source_id + suffix), str(raw),
                                       media_type=file.content_type or "", size_bytes=len(content))
                result = legal.save_law(parsed, {page.number: page.text for page in document.pages}, raw)
            return {**result, "source_id": source_id, "warnings": parsed.warnings, "processing": "synchronous"}
        except (ValueError, OSError) as exc:
            raise HTTPException(422, "Import rejected: " + str(exc)) from exc

    @router.get("/laws")
    def laws(include_pending: bool = False, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
        with store() as (_, legal):
            return {"items": legal.list_laws(include_pending=include_pending, limit=limit, offset=offset)}

    @router.post("/review/claim")
    def review(request: ReviewRequest):
        try:
            with store() as (_, legal):
                return legal.review_version(request.law_version_id, request.decision, request.reason,
                                            reviewer="local-token-operator", verified_source=request.verified_source)
        except KeyError as exc:
            raise HTTPException(404, "Unknown law version") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.get("/articles/exact")
    def article_exact(law_name: str = Query(min_length=1, max_length=200),
                      article_label: str = Query(min_length=1, max_length=100), as_of: Optional[date] = None):
        try:
            with store() as (_, legal):
                return legal.exact(law_name, article_label, as_of=as_of)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.get("/laws/{version_id}/wiki")
    def law_wiki(version_id: str, include_pending: bool = False):
        try:
            with store() as (_, legal):
                value = legal.version(version_id, include_pending=include_pending)
                return {"format": "markdown", "review_status": value["review_status"],
                        "markdown": render_law(value["law"], value["review_status"])}
        except KeyError as exc:
            raise HTTPException(404, "No accessible reviewed version") from exc

    @router.post("/procedures/preview")
    def procedure_preview(request: Procedure):
        try:
            articles = {}
            with store() as (_, legal):
                for requirement in request.requirements:
                    for article_id in requirement.article_ids:
                        rows = legal._rows("SELECT law_version_id FROM legal_articles WHERE article_id=?", (article_id,))
                        if not rows:
                            raise ValueError("unknown evidence article")
                        law = legal.version(rows[0]["law_version_id"])["law"]
                        articles.update({a.article_id: a for a in law.articles})
            return {"format": "markdown", "review_status": "pending_review",
                    "markdown": render_procedure(request, articles)}
        except (ValueError, KeyError) as exc:
            raise HTTPException(422, "Procedure preview requires valid reviewed source articles") from exc

    return router


def attach_legal_routes(app, root: Path):
    """Attach to one existing app, opt-in. Never replace ResearchWiki routes."""
    if os.environ.get("RESEARCHWIKI_ENABLE_LEGAL", "") == "1":
        app.include_router(create_router(root))
    return app
