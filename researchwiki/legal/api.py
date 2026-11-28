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
from .cases.store import CaseStore
from .procedure_store import ProcedureStore
from .demo_service import laws_search, graph as legal_graph, overview as legal_overview, evidence_answer

_MAX_BYTES = 10 * 1024 * 1024


class QueryRequest(Contract):
    query: str = Field(min_length=1, max_length=12000)
    as_of: Optional[date] = None


class CaseSearchRequest(Contract):
    query: str = Field(min_length=1, max_length=15000)
    top_k: int = Field(default=10, ge=1, le=50)
    query_id: str = Field(default="", max_length=80)


class ProcedureReviewRequest(Contract):
    decision: Literal["approved", "rejected", "needs_review"]
    reason: str = Field(min_length=1, max_length=4000)
    verified_source: bool = False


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
        return {"design": "1.1", "stage": "showcase_mvp", "planner": "rules",
                "implemented": ["law_upload", "version_review", "article_exact", "law_wiki_preview", "procedure_review_store", "lecard_offline_import", "case_lexical_search", "reviewed_source_graph", "extractive_qa", "web_demo", "intent_plan"],
                "not_implemented": ["auto_download_of_lecard", "graph_auto_extraction", "trained_case_reranker", "legal_dense_index", "llm_generated_qa", "production_rbac"]}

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

    # The following services share the same SQLite connection, token boundary,
    # and reviewed legal source contract. They do not launch a second RAG server.
    @router.get("/demo/overview")
    def demo_overview():
        with store() as (_, legal):
            return legal_overview(legal, ProcedureStore(legal.conn, legal), CaseStore(legal.conn))

    @router.get("/laws/search")
    def law_lookup(query: str = Query(default="", max_length=1000),
                   as_of: Optional[date] = None, top_k: int = Query(12, ge=1, le=30)):
        with store() as (_, legal):
            return {"items": laws_search(legal, query, as_of=as_of, top_k=top_k)}

    @router.get("/laws/{version_id}")
    def law_detail(version_id: str):
        try:
            with store() as (_, legal):
                entry = legal.version(version_id)
                return {"law": entry["law"].model_dump(mode="json"), "review_status": entry["review_status"]}
        except KeyError as exc:
            raise HTTPException(404, "No accessible approved law version") from exc

    @router.post("/procedures")
    def save_procedure(request: Procedure):
        try:
            with store() as (_, legal):
                return ProcedureStore(legal.conn, legal).upsert(request)
        except (KeyError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.post("/procedures/{procedure_id}/review")
    def review_procedure(procedure_id: str, request: ProcedureReviewRequest):
        try:
            with store() as (_, legal):
                return ProcedureStore(legal.conn, legal).review(
                    procedure_id, request.decision, request.reason, verified_source=request.verified_source)
        except KeyError as exc:
            raise HTTPException(404, "Unknown procedure") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.get("/procedures")
    def procedures(query: str = Query(default="", max_length=200), include_pending: bool = False):
        with store() as (_, legal):
            return {"items": ProcedureStore(legal.conn, legal).list(query=query, include_pending=include_pending)}

    @router.get("/procedures/{procedure_id}")
    def procedure_detail(procedure_id: str):
        try:
            with store() as (_, legal):
                return ProcedureStore(legal.conn, legal).get(procedure_id)
        except (KeyError, ValueError) as exc:
            raise HTTPException(404, "No reviewed procedure evidence") from exc

    @router.get("/cases/queries")
    def case_queries(limit: int = Query(12, ge=1, le=100)):
        with store() as (_, legal):
            return {"items": CaseStore(legal.conn).queries(limit)}

    @router.post("/cases/search")
    def case_search(request: CaseSearchRequest):
        try:
            with store() as (_, legal):
                return CaseStore(legal.conn).search(request.query, top_k=request.top_k, query_id=request.query_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.get("/cases/{case_id}")
    def case_detail(case_id: str):
        try:
            with store() as (_, legal):
                return CaseStore(legal.conn).get(case_id)
        except KeyError as exc:
            raise HTTPException(404, "Case not found") from exc

    @router.get("/cases/{case_id}/wiki")
    def case_wiki(case_id: str):
        try:
            with store() as (_, legal):
                entry = CaseStore(legal.conn).get(case_id)
                # This is an original-field overview, not an LLM-extracted legal judgment.
                parts = ["# " + entry["title"], "", "**LeCaRD 刑事司法候选文书 · 仅供相关性检索**",
                         "", "来源 ZIP：" + entry["archive_name"],
                         "候选文件：" + entry["source_member"],
                         "原始 JSON 摘要：" + entry["record_hash"],
                         "", "## 基本案情（ajjbqk）", "", entry["facts"],
                         "", "## 裁判结果（pjjg）", "", entry["outcome"] or "原始字段缺失", 
                         "", "## 文书原文（qw，节选）", "", entry["full_text"][:8000]]
                return {"format": "markdown", "case_id": case_id, "source": "LeCaRD",
                        "is_legal_authority": False, "markdown": "\n".join(parts)}
        except KeyError as exc:
            raise HTTPException(404, "Case not found") from exc

    @router.get("/graph")
    def knowledge_graph():
        with store() as (_, legal):
            return legal_graph(legal, ProcedureStore(legal.conn, legal), CaseStore(legal.conn))

    @router.post("/qa/ask")
    def grounded_qa(request: QueryRequest):
        with store() as (_, legal):
            return evidence_answer(legal, ProcedureStore(legal.conn, legal), CaseStore(legal.conn),
                                   request.query, as_of=request.as_of)

    return router


def attach_legal_routes(app, root: Path):
    """Attach to one existing app, opt-in. Never replace ResearchWiki routes."""
    if os.environ.get("RESEARCHWIKI_ENABLE_LEGAL", "") == "1":
        from fastapi.responses import FileResponse
        from fastapi.staticfiles import StaticFiles
        ui_root = Path(__file__).with_name("web")
        app.include_router(create_router(root))
        app.mount("/legal-demo/assets", StaticFiles(directory=str(ui_root)), name="legal-demo-assets")

        @app.get("/legal-demo", include_in_schema=False)
        def legal_demo_page():
            return FileResponse(ui_root / "index.html", media_type="text/html")
    return app
