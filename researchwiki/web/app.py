from __future__ import annotations

from uuid import UUID
from starlette.concurrency import run_in_threadpool

import hashlib
import json
import logging
import re
import threading
from urllib.parse import urlparse, urlencode
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, closing
from pathlib import Path
from typing import Annotated, Any, Dict, Iterator, List, Optional, Union

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile, Request
from fastapi.responses import FileResponse, StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, SecretStr

from ..verification.claims import is_current_support
from .. import __version__
from ..app import delete_source, do_ask_with_metadata, do_answer_events, do_search, ingest, initialize, rebuild
from ..compilation import CompilationService, compilation_status
from ..config import Config, load_config
from ..graph import extract_graph
from ..graph.research import project_research_graph
from ..graph.lineage import community_cache
from ..graph.navigation import GraphScopeError, UnknownGraphObject
from ..index.database import Database, IngestJobConflict
from ..index.source_text import chunk_settings
from ..llm.client import LLMClient
from ..models import StructuredPaper
from ..parsing.pdf import parse_file
from ..parsing.registry import available_parsers, parse_for_paper
from ..retrieval.search import fusion_settings
from ..secrets import read_deepseek_key, save_deepseek_key, delete_deepseek_key
from ..wiki.manager import parse_frontmatter
from ..wiki.refine import ModelRequired, published_evidence_flags
from ..wiki.governance import EntityGovernanceService, GovernanceConflict
from ..verification import ClaimsService


from .notes import WikiPageKey


LOGGER = logging.getLogger("researchwiki.web")
STATIC_ROOT = Path(__file__).with_name("static")
ALLOWED_SUFFIXES = {".pdf", ".txt", ".md", ".markdown", ".docx"}
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
PROCESSING_STATUSES = {"UPLOADED", "EXTRACTING", "EXTRACTED", "WIKI_CREATED"}
_INGEST_LOCK = threading.Lock()
_UPLOAD_LOCK = threading.Lock()
_SETTINGS_LOCK = threading.Lock()


class AskTurn(BaseModel):
    question: str = Field(min_length=1, max_length=4000)


class AskRequest(BaseModel):
    question: str = Field(min_length=2, max_length=4000)
    research_mode: str = Field(default="normal", pattern="^(normal|deep|auto)$")
    run_id: Optional[UUID] = None
    answer_policy: Optional[str] = Field(default=None, pattern="^(augmented|grounded)$")
    top_k: Optional[int] = Field(default=None, ge=1, le=20)
    evidence_scope: str = Field(default="hybrid", pattern="^(hybrid|wiki|raw)$")
    source_ids: Optional[List[Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]]] = Field(default=None, max_length=20)
    conversation_id: Optional[str] = Field(default=None, max_length=100)
    history: List[AskTurn] = Field(default_factory=list, max_length=6)
    semantic_verification: bool = False
    evidence_sufficiency: Optional[str] = Field(default=None, pattern="^(off|rules|llm)$")
    evidence_selection: Optional[bool] = None
    evidence_strategy: Optional[str] = Field(default=None, pattern=r"^A(?:[0-6]|5-(?:no-independent|no-retry|untargeted))$")
    experiment_ids: Optional[Dict[Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")],
                                  Annotated[str, Field(min_length=1, max_length=180)]]] = Field(default=None, max_length=20)

    context_wiki_keys: List[WikiPageKey] = Field(default_factory=list, max_length=4)
    context_note_ids: List[Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]] = Field(default_factory=list, max_length=4)

    def options(self):
        return {"top_k": self.top_k, "evidence_scope": self.evidence_scope,
                "source_ids": list(dict.fromkeys(self.source_ids)) if self.source_ids is not None else None,
                "history": [turn.model_dump() for turn in self.history], "conversation_id": self.conversation_id,
                "semantic_verification": self.semantic_verification, "evidence_selection": self.evidence_selection,
                **({"evidence_sufficiency": self.evidence_sufficiency} if self.evidence_sufficiency is not None else {}),
                **({"answer_policy": self.answer_policy} if self.answer_policy is not None else {}),
                **({"evidence_strategy": self.evidence_strategy} if self.evidence_strategy is not None else {}),
                **({"experiment_ids": self.experiment_ids} if self.experiment_ids is not None else {})}


class WikiRefineRequest(BaseModel):
    force_refresh: bool = False


class ClaimReviewRequest(BaseModel):
    status: str = Field(pattern="^(supported|contradicted|insufficient|pending_review)$")
    reason: str = Field(min_length=1, max_length=2000)
    statement: Optional[str] = Field(default=None, min_length=1, max_length=10000)
    quote: Optional[str] = Field(default=None, max_length=10000)


class DeepSeekCredentialRequest(BaseModel):
    api_key: SecretStr = Field(min_length=8, max_length=512)


class EntityPreviewRequest(BaseModel):
    left_id: str = Field(min_length=1, max_length=100)
    right_id: str = Field(min_length=1, max_length=100)
    target_id: str = Field(min_length=1, max_length=100)
    revision: int = Field(ge=0)
    fingerprint: str = Field(min_length=1, max_length=128)
    reason: str = Field(default="", max_length=2000)


class EntityAliasRequest(BaseModel):
    canonical_id: str = Field(min_length=1, max_length=100)
    alias: str = Field(min_length=1, max_length=300)
    revision: int = Field(ge=0)
    reason: str = Field(default="", max_length=2000)


class EntityCommitRequest(BaseModel):
    preview_token: str = Field(min_length=1, max_length=200)
    confirm: bool = False
    reason: str = Field(default="", max_length=2000)


class EntityRejectRequest(BaseModel):
    pair_id: str = Field(min_length=1, max_length=100)
    revision: int = Field(ge=0)
    fingerprint: str = Field(min_length=1, max_length=128)
    reason: str = Field(default="", max_length=2000)


class SeparateAutomaticEntitiesRequest(BaseModel):
    from_id: str = Field(min_length=1, max_length=100)
    to_id: str = Field(min_length=1, max_length=100)
    revision: int = Field(ge=0)


class EntityUndoRequest(BaseModel):
    operation_id: str = Field(min_length=1, max_length=100)
    revision: int = Field(ge=0)
    confirm: bool = False
    reason: str = Field(default="", max_length=2000)


def _check_local_settings_write(request: Request) -> None:
    """Defense in depth for credential updates on a no-auth localhost server."""
    client = request.client.host if request.client else ""
    host = request.headers.get("host", "")
    target = urlparse("http://" + host).hostname or ""
    # "testclient" / "testserver" exist only in in-process FastAPI tests.
    is_test_client = client == "testclient" and target == "testserver"
    from .local_access import local_peer
    docker_peer = getattr(request.app.state, "docker_bridge_peer", None)
    if not is_test_client and (not local_peer(client, docker_peer) or
                               target not in {"localhost", "127.0.0.1", "::1"}):
        raise HTTPException(status_code=403, detail="Model credentials can only be changed locally")
    if request.headers.get("x-rw-config-action") != "1":
        raise HTTPException(status_code=403, detail="Explicit settings action header required")
    if request.headers.get("sec-fetch-site", "").lower() == "cross-site":
        raise HTTPException(status_code=403, detail="Cross-origin settings changes are forbidden")
    origin = request.headers.get("origin")
    if origin and urlparse(origin).netloc.lower() != host.lower():
        raise HTTPException(status_code=403, detail="Cross-origin settings changes are forbidden")


def _relative_name(root: Path, value: str) -> str:
    if not value:
        return ""
    path = Path(value)
    try:
        # Public workspace references use a portable, URL-like separator.
        return path.resolve().relative_to(root.resolve()).as_posix()
    except (OSError, ValueError):
        return path.name


def _quality(config: Config, paper: Dict[str, Any]) -> Dict[str, Any]:
    reasons: List[str] = []
    status = str(paper.get("status") or "")
    if status == "FAILED":
        reasons.append(str(paper.get("error_message") or "处理失败"))
        return {"level": "error", "reasons": reasons}
    raw_path = str(paper.get("raw_path") or "")
    if raw_path and not Path(raw_path).exists():
        reasons.append("原始文件缺失")
    if status == "INDEXED":
        extraction_path = config.root / "data" / "extractions" / (str(paper.get("id")) + ".json")
        if not extraction_path.exists():
            reasons.append("结构化抽取文件缺失")
        else:
            try:
                value = json.loads(extraction_path.read_text(encoding="utf-8"))
                title = str(value.get("title") or "").casefold()
                generic = ("contents lists available" in title or title.startswith("information sciences "))
                sparse = not value.get("abstract") and not value.get("methods") and not value.get("topics")
                if generic or sparse:
                    reasons.append("抽取内容可能不完整，请核对标题与正文")
            except (OSError, ValueError, TypeError):
                reasons.append("结构化抽取文件无法读取")
    if reasons:
        return {"level": "warning", "reasons": reasons}
    if status in PROCESSING_STATUSES:
        return {"level": "processing", "reasons": []}
    return {"level": "ok", "reasons": []}


def _document(
    config: Config,
    paper: Dict[str, Any],
    include_extraction: bool = False,
    job: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    source_path = str(paper.get("source_path") or "")
    raw_path = str(paper.get("raw_path") or "")
    result: Dict[str, Any] = {
        "id": str(paper.get("id") or ""),
        "title": str(paper.get("title") or ""),
        "authors": paper.get("authors") or [],
        "year": paper.get("year"),
        "status": str(paper.get("status") or ""),
        "source_name": Path(source_path).name if source_path else "",
        "raw_name": Path(raw_path).name if raw_path else "",
        "source_ref": _relative_name(config.root, source_path),
        "raw_ref": _relative_name(config.root, raw_path),
        "file_type": Path(raw_path or source_path).suffix.lower().lstrip("."),
        "file_url": "/api/documents/" + str(paper.get("id") or "") + "/file?inline=true",
        "created_at": paper.get("created_at"),
        "updated_at": paper.get("updated_at"),
        "error_message": paper.get("error_message") or None,
        "retryable": str(paper.get("status")) == "FAILED" and bool(raw_path or source_path),
        "quality": _quality(config, paper),
        "job": {**job, "source_path": _relative_name(config.root, str(job.get("source_path") or ""))} if job else None,
    }
    if include_extraction:
        extraction_path = config.root / "data" / "extractions" / (result["id"] + ".json")
        if extraction_path.exists():
            try:
                result["extraction"] = json.loads(extraction_path.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                result["extraction"] = None
        else:
            result["extraction"] = None
        extraction = result.get("extraction") or {}
        if isinstance(extraction, dict) and extraction.get("source_hash") == result["id"]:
            metadata = extraction.get("extraction_meta")
            result["bibliographic"] = metadata.get("bibliographic") or {} if isinstance(metadata, dict) else {}
            # Read-only diagnosis from the existing extraction and review
            # bundle. No model call, no automatic task, no cache rewrite.
            from ..extraction.document_knowledge import knowledge_diagnostics
            from ..models import StructuredPaper
            from ..verification.claims import ClaimsService
            try:
                result["knowledge_diagnostics"] = knowledge_diagnostics(
                    StructuredPaper.from_dict(extraction), ClaimsService(config).load(result["id"]))
            except (OSError, ValueError, TypeError, AttributeError, KeyError):
                result["knowledge_diagnostics"] = {"mode": "unavailable", "items": [], "alias_candidates": []}
        if not result.get("bibliographic") and re.fullmatch(r"[a-f0-9]{64}", result["id"]):
            sidecar = config.root / "data" / "bibliography" / (result["id"] + ".json")
            try:
                value = json.loads(sidecar.read_text(encoding="utf-8"))
                if (isinstance(value, dict) and value.get("source_id") == result["id"]
                        and value.get("source_hash") == result["id"]
                        and all(value.get(name) == result.get(name) for name in ("title", "authors", "year"))):
                    result["bibliographic"] = value.get("provenance") or {}
            except (OSError, ValueError, TypeError):
                pass
    return result


def _drain_ingest_queue(root: Path) -> None:
    with _INGEST_LOCK:
        config = load_config(root)
        while True:
            database = Database(config.db_path)
            try:
                job = database.claim_next_ingest_job()
            finally:
                database.close()
            if not job:
                return
            source = Path(str(job.get("source_path") or ""))
            if not source.is_file():
                database = Database(config.db_path)
                try:
                    message = "Queued source file is missing; upload it again."
                    database.update_ingest_job(int(job["id"]), status="FAILED", stage="FAILED", error_message=message)
                    database.update_paper_status(str(job["source_id"]), "FAILED", message)
                finally:
                    database.close()
                continue
            try:
                ingest(
                    config,
                    source,
                    resume=True,
                    quality_mode=str(job.get("quality_mode") or "basic"),
                    job_id=int(job["id"]),
                    focus=str(job.get("focus") or ""),
                    force_refresh=bool(job.get("force_refresh")),
                    operation=str(job.get("operation") or "ingest"),
                )
            except Exception as exc:  # ingest persists FAILED before returning here
                LOGGER.warning("Background ingest job %s failed for %s: %s", job["id"], source.name, exc)


def _safe_upload_name(filename: str) -> str:
    base = Path(filename or "document").name
    safe = re.sub(r"[^\w.()\-\u3400-\u9fff]+", "-", base, flags=re.UNICODE).strip("-.")
    return safe[:160] or "document"


def _public_search_result(config: Config, item: Dict[str, Any]) -> Dict[str, Any]:
    content = re.sub(r"^---.*?---", "", str(item.get("content") or ""), flags=re.S).strip()
    return {
        "id": int(item.get("page_id") or 0),
        "title": str(item.get("title") or ""),
        "type": str(item.get("type") or ""),
        "path": _relative_name(config.root, str(item.get("path") or "")),
        "excerpt": content[:600],
        "score": item.get("score"),
        "retrieval_signals": item.get("retrieval_signals") or [],
        "sources": [_public_evidence(config, value) for value in item.get("sources") or []],
    }


def _public_evidence(config: Config, evidence: Dict[str, Any]) -> Dict[str, Any]:
    value = dict(evidence)
    for key in ("raw_path", "source_path"):
        if key in value:
            value[key] = _relative_name(config.root, str(value[key] or ""))
    if "original_name" in value:
        value["original_name"] = Path(str(value["original_name"] or "")).name
    source_id = str(value.get("source_id") or "")
    if source_id:
        page = max(1, int(value.get("page_number") or 1))
        value["file_url"] = f"/api/documents/{source_id}/file?inline=true#page={page}"
        if value.get("table_id") and value.get("row") is not None and value.get("column") is not None:
            query = urlencode({"row": value["row"], "column": value["column"]})
            value["evidence_url"] = f"/api/documents/{source_id}/experiments/{value['table_id']}/region?{query}"
            return value
        value["evidence_url"] = f"/api/documents/{source_id}/evidence?page={page}&start={int(value.get('char_start') or 0)}&end={int(value.get('char_end') or 0)}"
        parser = {key: value[key] for key in ("parser_id", "parser_version") if value.get(key)}
        if parser:
            value["evidence_url"] += "&" + urlencode(parser)
    return value


def _public_answer(config: Config, result: Dict[str, Any], question: str) -> Dict[str, Any]:
    result = dict(result)
    result["question"] = question
    result["degraded"] = result.get("mode") == "local_evidence" and bool(result.get("fallback_reason"))
    result["answer"] = str(result.get("answer") or "").replace(str(config.root.resolve()) + "/", "")
    result["sources"] = [{**_public_evidence(config, source), "path": _relative_name(config.root, str(source.get("path") or "")),
                          "provenance": [_public_evidence(config, value) for value in source.get("provenance") or []]}
                         for source in result.get("sources") or []]
    return result


def create_app(root: Union[str, Path] = ".", *, docker_bridge_peer: Optional[str] = None) -> FastAPI:
    if docker_bridge_peer is not None:
        from .local_access import bridge_peer
        docker_bridge_peer = bridge_peer(docker_bridge_peer)
    config = load_config(root)
    initialize(config)
    startup_db = Database(config.db_path)
    try:
        interrupted = startup_db.fail_interrupted()
        interrupted_jobs = startup_db.fail_interrupted_jobs()
    finally:
        startup_db.close()
    if interrupted:
        LOGGER.warning("Marked %s interrupted ingestion task(s) as FAILED", interrupted)
    if interrupted_jobs:
        LOGGER.warning("Marked %s interrupted persistent queue job(s) as FAILED", interrupted_jobs)
    ingest_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="researchwiki-ingest")

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        queue = Database(config.db_path)
        try:
            pending = queue.list_ingest_jobs(status="PENDING", limit=1)
        finally:
            queue.close()
        if pending:
            ingest_executor.submit(_drain_ingest_queue, config.root)
        yield
        ingest_executor.shutdown(wait=True, cancel_futures=False)

    app = FastAPI(title="ResearchWiki", version=__version__, lifespan=lifespan)
    app.state.config = config
    app.state.ingest_executor = ingest_executor
    if docker_bridge_peer is not None:
        from .local_access import DockerLocalAccess
        app.state.docker_bridge_peer = docker_bridge_peer
        app.add_middleware(DockerLocalAccess, gateway=docker_bridge_peer)
    from .reader_regions import register_region_routes
    register_region_routes(app, config)
    from .reader_tools import register_reader_tools
    register_reader_tools(app, config)
    from .library import metadata as library_metadata, register_library_routes
    register_library_routes(app, config)
    from .experiments import register_experiment_routes
    register_experiment_routes(app, config, _INGEST_LOCK)
    from .graph_retrieval import register_graph_retrieval_routes
    register_graph_retrieval_routes(app, config)
    from .chunks import register_chunk_routes
    register_chunk_routes(app, config)
    from .reading_reviews import register_reading_review_routes
    register_reading_review_routes(app, config, _INGEST_LOCK)
    from .structure import register_structure_routes
    register_structure_routes(app, config, _INGEST_LOCK)
    from .notes import register_note_routes
    register_note_routes(app, config, _INGEST_LOCK)
    entity_governance = EntityGovernanceService(config)
    app.state.entity_governance = entity_governance
    identity_db = Database(config.db_path)
    try:
        library_id = identity_db.library_id
    finally:
        identity_db.close()

    @app.exception_handler(IngestJobConflict)
    async def active_job_conflict(_request: Request, exc: IngestJobConflict) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    if STATIC_ROOT.exists():
        app.mount("/assets", StaticFiles(directory=str(STATIC_ROOT)), name="assets")

    def health_payload() -> Dict[str, Any]:
        llm = LLMClient(config.llm)
        return {
            "status": "ok",
            "service": "researchwiki",
            "version": __version__,
            "storage": {"type": "sqlite", "ready": config.db_path.exists(), "library_id": library_id},
            "qa": {"answer_policy": config.qa["answer_policy"]},
            "retrieval": {
                "type": "hybrid",
                "lexical": "sqlite-fts5",
                "evidence_selection": config.retrieval.get("evidence_selection") is True,
                "evidence_strategy": config.retrieval.get("evidence_strategy", "A2"),
                "vector_enabled": config.vector_config.get("enabled") is True,
                "graph_expansion": bool(config.retrieval.get("graph_expansion", True)),
                "max_context_chars": int(config.retrieval.get("max_context_chars", 48000)),
            },
            "llm": {
                "provider": llm.provider,
                "model": llm.model,
                "configured": llm.enabled,
                "note": "configured does not mean the remote model was contacted",
            },
        }

    @app.get("/health")
    @app.get("/api/health")
    def health() -> Dict[str, Any]:
        return health_payload()

    @app.get("/api/overview")
    def overview() -> Dict[str, Any]:
        db = Database(config.db_path)
        try:
            stats = db.overview()
            papers = db.list_papers(page=1, page_size=1000)["items"]
            recent = db.list_papers(page=1, page_size=6)["items"]
            warnings = sum(1 for paper in papers if _quality(config, paper)["level"] in {"warning", "error"})
            paper_titles = {str(paper.get("title") or "").casefold() for paper in papers}
            orphan_pages = sum(
                1
                for page in db.list_wiki_pages(page_type="paper", limit=2000)
                if str(page.get("title") or "").casefold() not in paper_titles
            )
            recent_documents = [
                _document(config, paper, job=db.latest_ingest_job(str(paper.get("id") or "")))
                for paper in recent
            ]
        finally:
            db.close()
        return {
            **stats,
            "recent_documents": recent_documents,
            "quality": {"documents_with_warnings": warnings, "orphan_paper_pages": orphan_pages},
            "system": health_payload(),
            "dataflow": [
                {"key": "documents", "label": "资料中心", "detail": "原文哈希 · 持久化导入"},
                {"key": "compilation", "label": "知识编译", "detail": "抽取缓存 · 跨论文聚合"},
                {"key": "wiki", "label": "Wiki 知识页", "detail": "引用 · 内链 · 人工笔记"},
                {"key": "graph", "label": "图谱与检索", "detail": "稳定节点边 · 证据对象"},
                {"key": "ask", "label": "可溯源问答", "detail": "流式回答 · 原文定位"},
            ],
        }

    @app.get("/api/documents")
    def list_documents(
        q: str = Query(default="", max_length=200),
        status: str = Query(default="", max_length=32),
        file_type: str = Query(default="", pattern="^(|pdf|md|markdown|txt|docx)$"),
        year: Optional[int] = Query(default=None, ge=1000, le=9999),
        reading_state: str = Query(default="", pattern="^(|unread|reading|studied|organized)$"),
        favorite: bool = False, tag: str = Query(default="", max_length=200),
        topic: str = Query(default="", max_length=200),
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=20, ge=1, le=100),
    ) -> Dict[str, Any]:
        db = Database(config.db_path)
        try:
            result = db.list_papers(query=q, status=status, page=page, page_size=page_size, file_type=file_type,
                                   year=year, reading_state=reading_state, favorite=favorite, tag=tag, topic=topic)
            prefs = library_metadata(db, [paper["id"] for paper in result["items"]])
            keys = ["paper:" + str(paper.get("id") or "") for paper in result["items"]]
            pages = {row["stable_id"]: int(row["id"]) for row in db.conn.execute(
                "SELECT id,stable_id FROM wiki_pages WHERE stable_id IN (%s)" % ",".join("?" * len(keys)), keys)} if keys else {}
            result["items"] = [
                {**_document(config, paper, job=db.latest_ingest_job(str(paper.get("id") or ""))),
                 "library": prefs[paper["id"]], "paper_page_id": pages.get("paper:" + str(paper.get("id") or ""))}
                for paper in result["items"]
            ]
        finally:
            db.close()
        return result

    @app.get("/api/documents/{paper_id}")
    def get_document(paper_id: str) -> Dict[str, Any]:
        db = Database(config.db_path)
        try:
            paper = db.get_paper(paper_id)
            if paper and str(paper.get("status")) == "DELETED":
                paper = None
            prefs = library_metadata(db, [paper_id])[paper_id] if paper else {}
            pages = db.list_pages_for_source(paper_id) if paper else []
            source_chunk_count = db.count_source_chunks(paper_id) if paper else 0
            job = db.latest_ingest_job(paper_id) if paper else None
            reviews = [value for value in db.list_reviews(status="OPEN", limit=500) if value.get("source_id") == paper_id]
        finally:
            db.close()
        if not paper:
            raise HTTPException(status_code=404, detail="Document not found")
        result = _document(config, paper, include_extraction=True, job=job)
        result["library"] = prefs
        result["wiki_pages"] = [
            {**page, "path": _relative_name(config.root, str(page.get("path") or ""))}
            for page in pages
        ]
        result["reviews"] = reviews
        result["original_text_indexed"] = source_chunk_count > 0
        result["original_text_chunks"] = source_chunk_count
        result["chunk_preview_enabled"] = config.retrieval.get("diagnostics", True) is True
        return result

    @app.post("/api/documents", status_code=202)
    async def upload_document(
        file: UploadFile = File(...),
        quality_mode: str = Form(default="basic"),
    ) -> Dict[str, Any]:
        quality_mode = quality_mode.strip().lower()
        if quality_mode not in {"basic", "standard", "high"}:
            raise HTTPException(status_code=400, detail="quality_mode must be basic, standard or high")
        filename = _safe_upload_name(file.filename or "document")
        suffix = Path(filename).suffix.lower()
        if suffix not in ALLOWED_SUFFIXES:
            raise HTTPException(status_code=415, detail="Supported formats: PDF, DOCX, TXT, MD")
        payload = await file.read(MAX_UPLOAD_BYTES + 1)
        await file.close()
        if not payload:
            raise HTTPException(status_code=400, detail="Uploaded file is empty")
        if len(payload) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Upload exceeds the 50 MiB limit")
        digest = hashlib.sha256(payload).hexdigest()
        inbox = config.root / "data" / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        source = inbox / (digest[:12] + "-" + filename)
        if not source.exists():
            source.write_bytes(payload)
        with _UPLOAD_LOCK:
            db = Database(config.db_path)
            try:
                existing = db.find_by_hash(digest)
                if existing and str(existing["status"]) != "DELETED":
                    current = db.get_paper(digest) or dict(existing)
                    job = db.latest_ingest_job(digest)
                    document = _document(config, current, job=job)
                    status = str(existing["status"])
                    if status == "FAILED":
                        action = "retry_required"
                    elif status == "INDEXED":
                        action = "already_indexed"
                    else:
                        action = "already_processing"
                    return {"document": document, "job": job, "deduplicated": True, "action": action}
                db.upsert_paper(digest, Path(filename).stem, [], None, str(source), "", "UPLOADED")
                db.register_source(
                    digest,
                    str(source),
                    "",
                    file.content_type or "application/octet-stream",
                    len(payload),
                )
                job = db.enqueue_ingest_job(
                    digest,
                    str(source),
                    quality_mode=quality_mode,
                    max_attempts=config.max_ingest_attempts,
                )
                paper = db.get_paper(digest)
            finally:
                db.close()
        app.state.ingest_executor.submit(_drain_ingest_queue, config.root)
        return {
            "document": _document(config, paper or {"id": digest, "title": filename, "status": "UPLOADED"}, job=job),
            "job": job,
            "deduplicated": False,
            "action": "queued",
        }

    @app.post("/api/documents/{paper_id}/retry", status_code=202)
    def retry_document(
        paper_id: str,
        quality_mode: str = Query(default="", max_length=16),
        force_refresh: bool = False, force: bool = False, confirm: bool = False,
    ) -> Dict[str, Any]:
        refresh = force_refresh or force
        if refresh and not confirm:
            raise HTTPException(status_code=400, detail="Set confirm=true to discard checkpoints and invalidate previous approvals")
        db = Database(config.db_path)
        try:
            paper = db.get_paper(paper_id)
            if paper and str(paper.get("status")) == "DELETED":
                paper = None
            if not paper:
                raise HTTPException(status_code=404, detail="Document not found")
            if str(paper.get("status")) != "FAILED" and not refresh:
                raise HTTPException(status_code=409, detail="Only failed documents can be retried")
            candidates = [
                Path(value)
                for value in (str(paper.get("raw_path") or ""), str(paper.get("source_path") or ""))
                if value
            ]
            source = next((path for path in candidates if path.is_file()), None)
            if source is None:
                raise HTTPException(status_code=409, detail="The source file is missing; upload it again")
            previous_job = db.latest_ingest_job(paper_id)
            requested_mode = quality_mode.strip().lower() or str((previous_job or {}).get("quality_mode") or config.quality_mode)
            if requested_mode not in {"basic", "standard", "high"}:
                raise HTTPException(status_code=400, detail="quality_mode must be basic, standard or high")
            if requested_mode == "basic" and ((previous_job or {}).get("focus") or
                    (previous_job or {}).get("operation") in {"enrich", "supplement"}):
                raise HTTPException(status_code=409, detail="A deep enrichment task cannot be retried as basic ingestion")
            if requested_mode != "basic" and not LLMClient(config.llm).enabled:
                raise HTTPException(status_code=409, detail="深度重试需要配置模型 API Key；未完成导入的资料可以选择快速重试。")
            job = db.retry_ingest_job(int(previous_job["id"]), requested_mode, force_refresh=refresh) if previous_job else None
            if job is None:
                job = db.enqueue_ingest_job(
                    paper_id,
                    str(source),
                    quality_mode=requested_mode,
                    max_attempts=config.max_ingest_attempts,
                    force_refresh=refresh,
                )
            db.update_paper_status(paper_id, "UPLOADED")
            updated = db.get_paper(paper_id)
        finally:
            db.close()
        app.state.ingest_executor.submit(_drain_ingest_queue, config.root)
        return {"document": _document(config, updated or paper, job=job), "job": job, "deduplicated": False, "action": "queued"}

    @app.post("/api/documents/{paper_id}/enrich", status_code=202)
    def enrich_document(
        paper_id: str,
        quality_mode: str = Query(default="standard", pattern="^(standard|high)$"),
        force_refresh: bool = False, force: bool = False, confirm: bool = False,
    ) -> Dict[str, Any]:
        """Explicitly reprocess an existing document with optional LLM analysis."""
        if not LLMClient(config.llm).enabled:
            raise HTTPException(status_code=409, detail="Deep extraction requires a configured model API key")
        refresh = force_refresh or force
        if refresh and not confirm:
            raise HTTPException(status_code=400, detail="Set confirm=true to force a paid recomputation and invalidate approvals")
        with _UPLOAD_LOCK:
            db = Database(config.db_path)
            try:
                paper = db.get_paper(paper_id)
                if not paper or str(paper.get("status")) == "DELETED" or not db.count_source_chunks(paper_id):
                    raise HTTPException(status_code=409, detail="Import basic source text before deep enrichment")
                candidates = [Path(v) for v in (str(paper.get("raw_path") or ""), str(paper.get("source_path") or "")) if v]
                source = next((p for p in candidates if p.is_file()), None)
                if source is None:
                    raise HTTPException(status_code=409, detail="Original source file is missing")
                job = db.enqueue_ingest_job(paper_id, str(source), quality_mode, config.max_ingest_attempts,
                                           force_refresh=refresh, operation="enrich")
            finally:
                db.close()
        app.state.ingest_executor.submit(_drain_ingest_queue, config.root)
        return {"action": "queued", "job": job, "source_id": paper_id}

    @app.get("/api/documents/{paper_id}/knowledge")
    def document_knowledge(paper_id: str) -> Dict[str, Any]:
        from ..extraction.paper_fusion import paper_knowledge
        from ..parsing.registry import paper_parser_identity
        from ..qa.retrieval import verified_document
        from ..wiki.entities import load_entity_registry
        from ..verification.claims import ClaimsService

        if not re.fullmatch(r"[a-f0-9]{64}", paper_id):
            raise HTTPException(status_code=404, detail="Document not found")
        with closing(Database(config.db_path)) as db:
            row = db.get_paper(paper_id)
            if not row or row["status"] == "DELETED":
                raise HTTPException(status_code=404, detail="Document not found")
            try:
                path = config.root / "data" / "extractions" / (paper_id + ".json")
                paper = StructuredPaper.from_dict(json.loads(path.read_text(encoding="utf-8")))
                if paper.source_hash != paper_id:
                    raise ValueError("论文身份已变化。")
                if paper.extraction_mode == "basic":
                    return {"source_id": paper_id, "mode": "basic", "entities": [], "mechanisms": []}
                source = verified_document(config, db, paper_id, paper_parser_identity(paper).get("parser_id", ""), {})
                if not source:
                    raise ValueError("原件或解析器不可用。")
                return paper_knowledge(paper, source[0], ClaimsService(config).load(paper_id),
                                       load_entity_registry(config.root, config.wiki_root))
            except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
                raise HTTPException(status_code=409, detail="请确认原件、抽取缓存和解析器仍然匹配。") from exc

    @app.post("/api/documents/{paper_id}/supplement", status_code=202)
    def supplement_document(
        request: Request,
        paper_id: str,
        focus: str = Query(pattern=r"^(method|experiment|overview|gap:[a-f0-9]{24})$"),
        force_refresh: bool = False, force: bool = False, confirm: bool = False,
    ) -> Dict[str, Any]:
        """Explicit on-demand update of a single research facet."""
        _check_local_settings_write(request)
        if not LLMClient(config.llm).enabled:
            raise HTTPException(status_code=409, detail="Focused extraction requires a model API key")
        refresh = force_refresh or force
        if refresh and not confirm:
            raise HTTPException(status_code=400, detail="Set confirm=true to force a paid recomputation and invalidate approvals")
        if focus.startswith("gap:"):
            report = document_knowledge(paper_id)
            target = next((item for item in report["mechanisms"] if "gap:" + item["id"] == focus), None)
            if not target or target["state"] != "missing":
                raise HTTPException(status_code=409, detail="请刷新诊断并选择当前缺少记录的原文步骤。")
        with _UPLOAD_LOCK:
            db = Database(config.db_path)
            try:
                paper = db.get_paper(paper_id)
                if not paper or paper.get("status") == "DELETED" or not db.count_source_chunks(paper_id):
                    raise HTTPException(status_code=409, detail="Import basic source text before supplementing")
                raw = Path(str(paper.get("raw_path") or ""))
                if not raw.is_file() or hashlib.sha256(raw.read_bytes()).hexdigest() != paper_id:
                    raise HTTPException(status_code=409, detail="Original source unavailable or changed")
                job = db.enqueue_ingest_job(paper_id, str(raw), "standard", config.max_ingest_attempts,
                                           force_refresh=refresh, operation="supplement", focus=focus)
            finally:
                db.close()
        app.state.ingest_executor.submit(_drain_ingest_queue, config.root)
        return {"action": "queued", "focus": focus, "job": job, "source_id": paper_id}

    @app.delete("/api/documents/{paper_id}")
    def remove_document(
        paper_id: str,
        confirm: bool = Query(default=False),
        delete_raw: bool = Query(default=True),
    ) -> Dict[str, Any]:
        if not confirm:
            raise HTTPException(status_code=400, detail="Set confirm=true to move this source and generated pages to the workspace trash")
        try:
            with _INGEST_LOCK:
                result = delete_source(config, paper_id, delete_raw=delete_raw)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        result["recoverable_from"] = _relative_name(config.root, str(result["recoverable_from"]))
        return result

    @app.get("/api/jobs")
    def list_jobs(
        status: str = Query(default="", max_length=20),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> Dict[str, Any]:
        db = Database(config.db_path)
        try:
            items = db.list_ingest_jobs(status=status, limit=limit)
        finally:
            db.close()
        for item in items:
            item["source_path"] = _relative_name(config.root, str(item.get("source_path") or ""))
        return {"items": items, "total": len(items)}

    @app.post("/api/jobs/{job_id}/retry", status_code=202)
    def retry_job(job_id: int, force_refresh: bool = False, force: bool = False, confirm: bool = False) -> Dict[str, Any]:
        refresh = force_refresh or force
        if refresh and not confirm:
            raise HTTPException(status_code=400, detail="Set confirm=true to force recomputation")
        db = Database(config.db_path)
        try:
            prior = db.get_ingest_job(job_id)
            if prior and prior["status"] in {"FAILED", "CANCELLED", "PAUSED"} and (
                prior.get("quality_mode") != "basic" and not LLMClient(config.llm).enabled
            ):
                raise HTTPException(status_code=409, detail="深度重试需要配置模型 API Key。")
            job = db.retry_ingest_job(job_id, force_refresh=refresh)
            if not job:
                raise HTTPException(status_code=409, detail="Only failed, cancelled, or paused jobs can be retried")
            db.update_paper_status(str(job["source_id"]), "UPLOADED")
        finally:
            db.close()
        app.state.ingest_executor.submit(_drain_ingest_queue, config.root)
        return {"job": job, "action": "queued"}

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: int) -> Dict[str, Any]:
        db = Database(config.db_path)
        try:
            if not db.cancel_ingest_job(job_id):
                raise HTTPException(status_code=409, detail="Only pending or paused jobs can be cancelled")
            job = db.get_ingest_job(job_id)
            if job:
                db.update_paper_status(str(job["source_id"]), "FAILED", "CANCELLED: queued import was cancelled; retry to resume.")
        finally:
            db.close()
        return {"job": job, "action": "cancelled"}

    @app.get("/api/reviews")
    def list_reviews(
        status: str = Query(default="OPEN", max_length=20),
        limit: int = Query(default=200, ge=1, le=500),
    ) -> Dict[str, Any]:
        db = Database(config.db_path)
        try:
            items = db.list_reviews(status=status, limit=limit)
        finally:
            db.close()
        for item in items:
            item["page_path"] = _relative_name(config.root, str(item.get("page_path") or ""))
        return {"items": items, "total": len(items)}

    @app.get("/api/claims")
    def list_claims(source_id: str = Query(default="", max_length=64),
                    status: str = Query(default="", pattern="^(|supported|contradicted|insufficient|pending_review)$"),
                    limit: int = Query(default=200, ge=1, le=500)) -> Dict[str, Any]:
        service = ClaimsService(config)
        if source_id and not re.fullmatch(r"[a-f0-9]{64}", source_id):
            raise HTTPException(status_code=422, detail="Invalid source ID")
        db = Database(config.db_path)
        try:
            papers = db.list_papers(page=1, page_size=10000)["items"]
        finally:
            db.close()
        paths = {}
        manifest = CompilationService(config).manifest()
        for page in manifest.get("pages", []):
            for claim in page.get("claims", []):
                paths.setdefault(claim["claim_id"], []).append({"title": page["title"], "path": page["path"]})
        items, summary = [], {}
        for paper in papers:
            if source_id and source_id != paper["id"]:
                continue
            try:
                bundle = service.load(paper["id"])
            except (OSError, ValueError):
                continue
            for claim in bundle.get("claims", []):
                state = str(claim.get("verification", {}).get("status") or "insufficient")
                if state == "supported" and not is_current_support(claim):
                    state = "pending_review"
                    claim = {**claim, "verification": {**claim["verification"], "status": state,
                             "reason": "验证规则已更新，请重新编译 Wiki 以核验这条历史论断。"}}
                summary[state] = summary.get(state, 0) + 1
                if not status or state == status:
                    evidence = _public_evidence(config, {**claim.get("evidence", {}), "source_id": paper["id"]})
                    items.append({**claim, "evidence": evidence, "source_title": paper["title"], "wiki_pages": paths.get(claim["claim_id"], []),
                                  "file_url": "/api/documents/" + paper["id"] + "/file?inline=true"})
        return {"items": items[:limit], "total": len(items), "summary": summary, "truncated": len(items) > limit}

    @app.post("/api/documents/{source_id}/claims/{claim_id}/review")
    def review_claim(source_id: str, claim_id: str, request: ClaimReviewRequest) -> Dict[str, Any]:
        service = ClaimsService(config)
        try:
            with _INGEST_LOCK:
                path = service.path(source_id)
                previous = path.read_bytes() if path.is_file() else None
                claim = service.review(source_id, claim_id, request.status, request.reason,
                                       statement=request.statement, quote=request.quote)
                report = CompilationService(config).run()
                if report.get("status") != "succeeded":
                    if previous is not None:
                        service.write(path, json.loads(previous))
                    else:
                        path.unlink(missing_ok=True)
                    raise ValueError("审核与重编译未生效：" + str(report.get("error") or report.get("diagnostics")))
                try:
                    stats = rebuild(config)
                except Exception as exc:
                    return {"claim": claim, "saved": True, "compilation": {"status": report["status"], "id": report["id"]},
                            "index": None, "reindex_error": str(exc), "message": "审核与 Wiki 已保存；索引未完成，请重新构建索引。"}
                return {"claim": claim, "compilation": {"status": report["status"], "id": report["id"]}, "index": stats}
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/reviews/{review_id}/resolve")
    def resolve_review(review_id: int) -> Dict[str, Any]:
        db = Database(config.db_path)
        try:
            resolved = db.resolve_review(review_id)
        finally:
            db.close()
        if not resolved:
            raise HTTPException(status_code=404, detail="Open review not found")
        return {"id": review_id, "status": "RESOLVED"}

    @app.get("/api/documents/{paper_id}/file")
    def download_document(paper_id: str, inline: bool = False) -> FileResponse:
        db = Database(config.db_path)
        try:
            paper = db.get_paper(paper_id)
        finally:
            db.close()
        if not paper or paper.get("status") == "DELETED" or not paper.get("raw_path"):
            raise HTTPException(status_code=404, detail="Source file not found")
        path = Path(str(paper["raw_path"])).resolve()
        raw_root = (config.root / "raw" / "papers").resolve()
        if not path.exists() or not path.is_relative_to(raw_root):
            raise HTTPException(status_code=404, detail="Source file not found")
        return FileResponse(path, filename=path.name, content_disposition_type="inline" if inline else "attachment")

    @app.get("/api/documents/{paper_id}/evidence")
    def get_document_evidence(paper_id: str, page: int = Query(default=1, ge=1),
                             start: int = Query(default=0, ge=0), end: int = Query(default=0, ge=0),
                             parser_id: str = Query(default="", max_length=80),
                             parser_version: str = Query(default="", max_length=160),
                             highlight: bool = False) -> Dict[str, Any]:
        response = download_document(paper_id, inline=True)
        path = Path(response.path)
        if hashlib.sha256(path.read_bytes()).hexdigest() != paper_id:
            raise HTTPException(status_code=409, detail="Source hash changed; original evidence cannot be verified")
        cache = config.root / "data" / "extractions" / (paper_id + ".json")
        try:
            if not parser_id and cache.is_file():
                # Bibliography and older Wiki links predate parser query args.
                # Their offsets belong to the extraction, not the UI default.
                try:
                    payload = json.loads(cache.read_text(encoding="utf-8"))
                    if not isinstance(payload, dict) or payload.get("source_hash") != paper_id:
                        raise ValueError("Extraction source identity changed")
                    document = parse_for_paper(path, StructuredPaper.from_dict(payload))
                except (OSError, ValueError, TypeError, RuntimeError) as exc:
                    raise HTTPException(status_code=409, detail="Stored evidence parser cannot be verified; re-extract the source") from exc
            else:
                document = parse_file(path, backend=parser_id) if parser_id else parse_file(path)
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if parser_version and document.parser_version != parser_version:
            raise HTTPException(status_code=409, detail="Parser version changed; rebuild the source index before citing this span")
        target = next((value for value in document.pages if value.number == page), None)
        if target is None or start > len(target.text) or (end and (end < start or end > len(target.text))):
            raise HTTPException(status_code=422, detail="Evidence locator is outside the parsed source")
        stop = min(end or start + 4000, len(target.text), start + 10000)
        location = {}
        if highlight and path.suffix.lower() == ".pdf":
            from ..parsing.pdf_locator import locate_pdf_span
            content = path.read_bytes()
            if hashlib.sha256(content).hexdigest() != paper_id:
                raise HTTPException(409, "Source hash changed; original evidence cannot be verified")
            location["highlight"] = locate_pdf_span(content, document, page, start, stop)
        return {**location, "source_id": paper_id, "page_number": page, "char_start": start, "char_end": stop,
                "text": target.text[start:stop], "source_hash_verified": True,
                "parser_id": document.parser_id, "parser_version": document.parser_version,
                "pagination": "physical" if path.suffix.lower() == ".pdf" else "logical",
                "file_url": f"/api/documents/{paper_id}/file?inline=true#page={page}"}

    @app.get("/api/documents/{paper_id}/reading")
    def get_document_reading(paper_id: str) -> Dict[str, Any]:
        """Paper Wiki reader state. Reads the library only; never calls a model."""
        if not re.fullmatch(r"[0-9a-f]{64}", paper_id):
            raise HTTPException(status_code=404, detail="Document not found")
        db = Database(config.db_path)
        try:
            paper = db.get_paper(paper_id)
            page = db.conn.execute("SELECT id,stable_id,title FROM wiki_pages WHERE stable_id=?",
                                   ("paper:" + paper_id,)).fetchone()
            prefs = library_metadata(db, [paper_id])[paper_id] if paper else {}
            job = db.latest_ingest_job(paper_id) if paper else None
        finally:
            db.close()
        if not paper or paper.get("status") == "DELETED":
            raise HTTPException(status_code=404, detail="Document not found")
        raw_path = Path(str(paper.get("raw_path") or ""))
        file_type = raw_path.suffix.lower().lstrip(".")
        original = "missing"
        try:
            resolved = raw_path.resolve()
            if paper.get("raw_path") and resolved.is_file() and resolved.is_relative_to((config.root / "raw" / "papers").resolve()):
                digest = hashlib.sha256()
                with resolved.open("rb") as handle:
                    for part in iter(lambda: handle.read(1024 * 1024), b""):
                        digest.update(part)
                original = "verified" if digest.hexdigest() == paper_id else "changed"
        except OSError:
            original = "missing"
        mode = None
        cache = config.root / "data" / "extractions" / (paper_id + ".json")
        try:
            payload = json.loads(cache.read_text(encoding="utf-8")) if cache.is_file() else {}
            if isinstance(payload, dict) and payload.get("source_hash") == paper_id:
                mode = payload.get("extraction_mode") or None
        except (OSError, ValueError):
            mode = None
        return {
            "source_id": paper_id, "title": str(paper.get("title") or ""), "status": str(paper.get("status") or ""),
            "file_type": file_type, "original": original,
            "file_url": f"/api/documents/{paper_id}/file?inline=true" if original == "verified" else "",
            "library": prefs,
            "extraction_mode": mode, "deep_read": mode in {"deep", "high"},
            "job_status": (job or {}).get("status"),
            "paper_page": {"id": int(page["id"]), "stable_id": page["stable_id"], "title": page["title"]} if page else None,
        }

    @app.get("/api/compilation")
    def get_compilation() -> Dict[str, Any]:
        return {**compilation_status(config), "busy": _INGEST_LOCK.locked()}

    @app.get("/api/compilation/history")
    def get_compilation_history() -> Dict[str, Any]:
        items = CompilationService(config).history()
        return {"items": items, "total": len(items)}

    @app.post("/api/compilation/build")
    def build_compilation() -> Dict[str, Any]:
        if not _INGEST_LOCK.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="导入或编译正在运行，请完成后再试。")
        try:
            report = CompilationService(config).run()
            if report.get("status") == "succeeded":
                report["index"] = rebuild(config)
            return report
        finally:
            _INGEST_LOCK.release()

    def knowledge_entity_for_page(page_id: int) -> str:
        db = Database(config.db_path)
        try:
            page = db.get_wiki_page(page_id)
        finally:
            db.close()
        if not page or page["type"] not in {"method", "dataset", "topic"}:
            raise HTTPException(status_code=404, detail="未找到可综合的方法、数据集或主题页。")
        return str(parse_frontmatter(page["content"]).get("id") or "")

    @app.get("/api/wiki/pages/{page_id}/knowledge/preview")
    def preview_knowledge(page_id: int) -> Dict[str, Any]:
        entity_id = knowledge_entity_for_page(page_id)
        try:
            return CompilationService(config).knowledge_preview(entity_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/wiki/pages/{page_id}/knowledge/confirm")
    def confirm_knowledge(page_id: int, payload: EntityCommitRequest) -> Dict[str, Any]:
        if not payload.confirm:
            raise HTTPException(status_code=400, detail="请核对预览后确认知识更新。")
        if not _INGEST_LOCK.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="请在当前导入、编译和审核任务完成后重试。")
        try:
            entity_id = knowledge_entity_for_page(page_id)
            report = CompilationService(config).run(fusion=(entity_id, payload.preview_token))
            if report["status"] != "succeeded":
                raise HTTPException(status_code=409, detail=report.get("error") or "知识更新失败。")
            return {"ok": True, "entity_id": entity_id, "index": rebuild(config)}
        finally:
            _INGEST_LOCK.release()

    @app.get("/api/wiki/pages/{page_id}/knowledge/history")
    def knowledge_history(page_id: int):
        from ..wiki import synthesis
        entity_id = knowledge_entity_for_page(page_id)
        try:
            return synthesis.history(synthesis.read_record(config.root, entity_id))
        except (ValueError, OSError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/api/wiki/pages/{page_id}/knowledge/history/{revision}")
    def knowledge_revision(page_id: int, revision: int):
        from ..wiki import synthesis
        entity_id = knowledge_entity_for_page(page_id)
        try:
            return synthesis.revision_snapshot(synthesis.read_record(config.root, entity_id), revision)
        except (ValueError, OSError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/api/wiki/pages/{page_id}/knowledge/history/{revision}/preview")
    def preview_knowledge_restore(page_id: int, revision: int):
        try:
            return CompilationService(config).knowledge_restore_preview(knowledge_entity_for_page(page_id), revision)
        except (ValueError, OSError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/wiki/pages/{page_id}/knowledge/history/{revision}/restore")
    def restore_knowledge(page_id: int, revision: int, payload: EntityCommitRequest):
        if not payload.confirm:
            raise HTTPException(400, "请核对差异后确认恢复历史知识。")
        if not _INGEST_LOCK.acquire(blocking=False):
            raise HTTPException(409, "资料库正在更新，请稍后重试。")
        try:
            entity_id = knowledge_entity_for_page(page_id)
            report = CompilationService(config).run(restore=(entity_id, revision, payload.preview_token))
            if report["status"] != "succeeded":
                raise HTTPException(409, report.get("error") or "历史版本恢复失败。")
            return {"ok": True, "entity_id": entity_id, "index": rebuild(config)}
        finally:
            _INGEST_LOCK.release()

    @app.post("/api/wiki/pages/{page_id}/refine")
    def refine_wiki_page(page_id: int, request: Optional[WikiRefineRequest] = None):
        model = LLMClient(config.llm)
        if not _INGEST_LOCK.acquire(blocking=False):
            raise HTTPException(409, "资料库正在更新，请稍后重试。")
        try:
            db = Database(config.db_path)
            try:
                page = db.get_wiki_page(page_id)
            finally:
                db.close()
            if not page:
                raise HTTPException(404, "页面不存在")
            service = CompilationService(config)
            article = service.refresh_article(parse_frontmatter(page["content"]).get("id", ""), model,
                                              force_refresh=bool(request and request.force_refresh))
            report = service.run()
            if report["status"] != "succeeded":
                raise HTTPException(409, "综合已缓存，请检查编译诊断。")
            rebuild(config)
            return {"status":article["status"],"items":len(article["items"]),"rejected":article["rejected"]}
        except ModelRequired as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except (RuntimeError, OSError) as exc:
            raise HTTPException(502, "综合服务暂时不可用，可重试。") from exc
        finally:
            _INGEST_LOCK.release()

    @app.post("/api/wiki/topics/{page_id}/synthesize")
    def synthesize_wiki_topic(page_id: int) -> Dict[str, Any]:
        """Optional LLM-only synthesis; never runs during the normal compiler."""
        from ..extraction.synthesis import synthesize_compiled_topic
        if not LLMClient(config.llm).enabled:
            raise HTTPException(status_code=409, detail="跨论文深度汇总需要配置模型 API Key")
        if not _INGEST_LOCK.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="已有资料导入或知识编译任务正在运行")
        try:
            db = Database(config.db_path)
            try:
                page = db.get_wiki_page(page_id)
            finally:
                db.close()
            if not page or page.get("type") != "topic":
                raise HTTPException(status_code=404, detail="未找到研究主题 Wiki 页面")
            try:
                summary = synthesize_compiled_topic(config, str(page["title"]))
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            except RuntimeError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
            report = CompilationService(config).run()
            if report["status"] != "succeeded":
                raise HTTPException(status_code=409, detail="汇总已缓存，但 Wiki 编译失败，请检查编译诊断")
            rebuild(config)
            return {"ok": True, "topic": page["title"],
                    "claim_count": len(summary["claims"]),
                    "question_count": len(summary["open_questions"]),
                    "review_status": summary["review_status"]}
        finally:
            _INGEST_LOCK.release()

    def governance_call(operation, mutation: bool = False):
        acquired = False
        try:
            if mutation:
                acquired = _INGEST_LOCK.acquire(blocking=False)
                if not acquired:
                    raise GovernanceConflict("正在导入、编译或审核，请稍后重试。")
            return operation()
        except GovernanceConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            if acquired:
                _INGEST_LOCK.release()

    @app.get("/api/entities/governance")
    def get_entity_governance(type: str = Query(default="", pattern="^(|method|dataset|topic)$"),
                              q: str = Query(default="", max_length=200),
                              limit: int = Query(default=100, ge=1, le=500)) -> Dict[str, Any]:
        return governance_call(lambda: entity_governance.list(type, q, limit))

    @app.get("/api/entities/candidates/{pair_id}")
    def get_entity_candidate(pair_id: str) -> Dict[str, Any]:
        return governance_call(lambda: entity_governance.detail(pair_id))

    @app.post("/api/entities/preview")
    def preview_entity_merge(request: EntityPreviewRequest, http_request: Request) -> Dict[str, Any]:
        _check_local_settings_write(http_request)
        return governance_call(lambda: entity_governance.preview(**request.model_dump()))

    @app.post("/api/entities/aliases/preview")
    def preview_entity_alias(request: EntityAliasRequest, http_request: Request) -> Dict[str, Any]:
        _check_local_settings_write(http_request)
        return governance_call(lambda: entity_governance.preview_alias(**request.model_dump()))

    @app.post("/api/entities/merge")
    def confirm_entity_merge(request: EntityCommitRequest, http_request: Request) -> Dict[str, Any]:
        _check_local_settings_write(http_request)
        return governance_call(lambda: entity_governance.commit(**request.model_dump()), True)

    @app.post("/api/entities/reject")
    def reject_entity_merge(request: EntityRejectRequest, http_request: Request) -> Dict[str, Any]:
        _check_local_settings_write(http_request)
        return governance_call(lambda: entity_governance.reject(**request.model_dump()), True)

    @app.post("/api/entities/separate-automatic")
    def separate_automatic_entities(request: SeparateAutomaticEntitiesRequest, http_request: Request) -> Dict[str, Any]:
        _check_local_settings_write(http_request)
        return governance_call(lambda: entity_governance.separate_automatic(**request.model_dump()), True)

    @app.post("/api/entities/undo")
    def undo_entity_change(request: EntityUndoRequest, http_request: Request) -> Dict[str, Any]:
        _check_local_settings_write(http_request)
        return governance_call(lambda: entity_governance.undo(**request.model_dump()), True)

    @app.get("/api/wiki/pages")
    def list_wiki_pages(
        q: str = Query(default="", max_length=200),
        type: str = Query(default="", max_length=32),
        limit: int = Query(default=100, ge=1, le=500),
        stable_id: str = Query(default="", max_length=100),
    ) -> Dict[str, Any]:
        # Stable entity identity is canonical; declared aliases remain searchable.
        compiler = CompilationService(config)
        manifest = compiler.manifest()
        requested_id = stable_id
        if stable_id:
            stable_id = compiler.entities.resolve_id(stable_id)
        by_path = {
            str(item.get("path") or ""): item
            for item in manifest.get("pages", [])
            if isinstance(item, dict)
        }
        def localized(page: Dict[str, Any]) -> Dict[str, Any]:
            relative = _relative_name(config.root, str(page.get("path") or ""))
            compiled = by_path.get(relative, {})
            return {**page, "path": relative,
                    "display_title": compiled.get("display_title") or page.get("title") or "",
                    "source_count": len(set(compiled.get("sources", []))),
                    "supported_claim_count": sum(is_current_support(c) for c in compiled.get("claims", []))}

        db = Database(config.db_path)
        try:
            if q.strip() and re.search(r"[\u3400-\u9fff]", q):
                # Retain display-title matches and declared Chinese synonyms.
                alias_matches = {row["id"] for row in db.list_wiki_pages(query=q, page_type=type, limit=100000, stable_id=stable_id)}
                all_pages = [localized(row) for row in db.list_wiki_pages(page_type=type, limit=100000, stable_id=stable_id)]
                found = [item for item in all_pages if item["id"] in alias_matches or q.casefold() in
                         (item["title"] + " " + item["display_title"]).casefold()]
                total = len(found)
                pages = found[:limit]
            else:
                pages = [localized(row) for row in db.list_wiki_pages(query=q, page_type=type, limit=limit, stable_id=stable_id)]
                total = len(pages) if stable_id else db.count_wiki_pages(query=q, page_type=type)
        finally:
            db.close()
        result = {"items": pages, "total": total}
        if requested_id != stable_id and pages:
            result["redirected_from"] = requested_id
        return result

    @app.get("/api/wiki/pages/{page_id}")
    def get_wiki_page(page_id: int) -> Dict[str, Any]:
        db = Database(config.db_path)
        try:
            original_page_id = page_id
            page_id = entity_governance.redirect_page_id(page_id, db)
            page = db.get_wiki_page(page_id)
            related = db.related_pages(page_id) if page else []
            backlinks = [dict(row) for row in db.conn.execute(
                "SELECT DISTINCT p.id,p.title,p.type,p.path FROM links l JOIN wiki_pages p ON p.id=l.source_id WHERE l.target_id=? ORDER BY p.title", (page_id,))] if page else []
            outgoing = [dict(row) for row in db.conn.execute(
                "SELECT DISTINCT p.id,p.title,p.type,p.path FROM links l JOIN wiki_pages p ON p.id=l.target_id WHERE l.source_id=? ORDER BY p.title", (page_id,))] if page else []
        finally:
            db.close()
        if not page:
            raise HTTPException(status_code=404, detail="Wiki page not found")
        if original_page_id != page_id:
            page["redirected_from"] = original_page_id
        page["path"] = _relative_name(config.root, str(page.get("path") or ""))
        metadata = parse_frontmatter(str(page.get("content") or ""))
        page["display_title"] = str(metadata.get("display_title") or page["title"])
        if page["type"] == "paper":
            page["experiment_source_id"] = metadata.get("source_hash")
        declared_sources = metadata.get("sources") or []
        if not isinstance(declared_sources, list):
            declared_sources = []
        compiler = CompilationService(config)
        compiled_page = next((item for item in compiler.manifest().get("pages", []) if item["path"] == page["path"]), {})
        if any(not is_current_support(c) for c in compiled_page.get("claims", []) if isinstance(c, dict)):
            raise HTTPException(409, "本页含旧验证规则发布的论断，请运行 rw compile 重新核验论文后阅读。")
        claims = compiled_page.get("evidence", [])
        refined = compiled_page.get("refined_evidence", [])
        issued = []
        content = page.get("content") or ""
        trusted_markup = "](#rw-evidence)" in content and compiler.owns_generated_body(content, compiled_page)
        if trusted_markup:
            issued = claims
        valid = []
        if issued or refined:
            with closing(Database(config.db_path, readonly=True)) as current:
                valid = list(published_evidence_flags(config, current, [*issued, *refined]))
        if not all(valid[len(issued):]):
            raise HTTPException(409, "本页综合的原文或论断已变化，请先重新编译 Wiki。")
        # A card also needs the original span from this very compile. Rebuilding
        # an index or retaining a plain source fallback must never rebind [n].
        claim_spans = {r["claim_id"]: r for r, ok in zip(issued, valid) if ok}
        eligible = set()
        claim_order = {item["claim_id"]: index for index, item in enumerate(compiled_page.get("evidence", []), 1) if item.get("claim_id")}
        order = {str(value): index for index, value in enumerate(declared_sources, 1)}
        def citation_order(source: Dict[str, Any]) -> int:
            return claim_order.get(str(source.get("claim_id")), order.get(str(source.get("source_id")), len(order) + len(claim_order) + 1))
        sources = sorted(page.get("sources") or [], key=citation_order)
        numbered = []
        fallback_index = max(claim_order.values(), default=0)
        source_names={s.get("source_id"):s for s in sources}
        for ref in compiled_page.get("refined_evidence", []):
            owner=source_names.get(ref["source_id"],{})
            ref={**{k:owner[k] for k in ("original_name","source_path","paper_title") if k in owner},**ref}
            fallback_index += 1
            numbered.append({**_public_evidence(config, ref), "citation_index":fallback_index})
            if trusted_markup:
                eligible.add(fallback_index)
        page["refinement_status"] = compiled_page.get("refinement_status","not_generated")
        page["refined_items"] = compiled_page.get("refined_items", 0)
        for source in sources:
            citation_index = claim_order.get(str(source.get("claim_id")))
            span = claim_spans.get(source.get("claim_id"))
            if span and all(source.get(key) == span.get(key) for key in (
                "source_id", "parser_id", "parser_version", "page_number", "char_start", "char_end", "evidence_text"
            )):
                eligible.add(citation_index)
            if citation_index is None:
                fallback_index += 1
                citation_index = fallback_index
            numbered.append({**_public_evidence(config, source), "citation_index": citation_index})
        page["extraction_granularity"] = config.wiki_granularity
        page["source_count"] = len(set(declared_sources))
        page["supported_claim_count"] = len(compiled_page.get("claims", []))
        page["sources"] = sorted(numbered,key=lambda item:item["citation_index"])
        page["wiki_citation_indices"] = sorted(eligible)
        page["backlinks"] = [{**item, "path": _relative_name(config.root, str(item["path"]))} for item in backlinks]
        page["outgoing"] = [{**item, "path": _relative_name(config.root, str(item["path"]))} for item in outgoing]
        page["related"] = [
            {**item, "path": _relative_name(config.root, str(item.get("path") or ""))}
            for item in related
        ]
        return page

    @app.get("/api/graph/research")
    def get_research_graph(
        center: str = Query(default="", max_length=100),
        depth: int = Query(default=1, ge=1, le=2),
        limit: int = Query(default=130, ge=1, le=400),
        community: str = Query(default="", max_length=100),
        topic: str = Query(default="", max_length=100),
        method_category: str = Query(default="", max_length=32),
        papers: str = Query(default="", max_length=1500),
        year_min: Optional[int] = Query(default=None, ge=1000, le=9999),
        year_max: Optional[int] = Query(default=None, ge=1000, le=9999),
        compare: bool = False,
        overview: bool = False,
        include_derived: bool = False,
        timeline_offset: Optional[int] = Query(default=None, ge=0),
    ) -> Dict[str, Any]:
        db = Database(config.db_path)
        try:
            center = entity_governance.redirect_graph_center(center, db)
            paper_ids = tuple(p.strip() for p in papers.split(",") if p.strip())
            with community_cache(config.root, db.library_id) as history:
                return project_research_graph(
                    db, config.root, center=center or None, depth=depth, limit=limit, wiki_root=config.wiki_root,
                    community=community, topic=topic, paper_ids=paper_ids, year_min=year_min, year_max=year_max,
                    compare=compare, include_derived=include_derived, timeline_offset=timeline_offset, overview=overview,
                    method_category=method_category,
                    community_match_threshold=config.community_match_threshold, lineage_conn=history)
        except UnknownGraphObject as exc:
            raise HTTPException(404, str(exc)) from exc
        except GraphScopeError as exc:
            raise HTTPException(422, str(exc)) from exc
        finally:
            db.close()

    @app.get("/api/graph")
    def get_graph(limit: int = Query(default=500, ge=1, le=2000)) -> Dict[str, Any]:
        db = Database(config.db_path)
        try:
            if db.graph_overview()["stats"]["nodes"] == 0 and db.count_wiki_pages() > 0:
                extract_graph(db, wiki_root=config.wiki_root)
            value = db.graph(limit=limit)
        finally:
            db.close()
        for node in value["nodes"]:
            node["path"] = _relative_name(config.root, str(node.get("path") or ""))
            node["source_doc"] = Path(str(node.get("source_doc") or "")).name
        return value

    @app.get("/api/graph/nodes")
    def get_graph_nodes(
        type: str = Query(default="", max_length=32),
        q: str = Query(default="", max_length=200),
        limit: int = Query(default=2000, ge=1, le=10000),
    ) -> Dict[str, Any]:
        db = Database(config.db_path)
        try:
            if db.graph_overview()["stats"]["nodes"] == 0 and db.count_wiki_pages() > 0:
                extract_graph(db, wiki_root=config.wiki_root)
            items = db.list_graph_nodes(node_type=type, query=q, limit=limit)
        finally:
            db.close()
        for node in items:
            node["path"] = _relative_name(config.root, str(node.get("path") or ""))
            node["source_doc"] = Path(str(node.get("source_doc") or "")).name
        return {"items": items, "total": len(items)}

    @app.get("/api/graph/edges")
    def get_graph_edges(
        semantic: str = Query(default="", max_length=32),
        limit: int = Query(default=10000, ge=1, le=20000),
    ) -> Dict[str, Any]:
        db = Database(config.db_path)
        try:
            if db.graph_overview()["stats"]["nodes"] == 0 and db.count_wiki_pages() > 0:
                extract_graph(db, wiki_root=config.wiki_root)
            items = db.list_graph_edges(semantic=semantic, limit=limit)
        finally:
            db.close()
        return {"items": items, "total": len(items)}

    @app.post("/api/graph/extract")
    def reextract_graph() -> Dict[str, Any]:
        with _INGEST_LOCK:
            db = Database(config.db_path)
            try:
                value = extract_graph(db, wiki_root=config.wiki_root)
            finally:
                db.close()
        return {
            "ok": True,
            "mode": value["mode"],
            "stats": value["stats"],
            "generated_at": value["generated_at"],
            "digest": value["digest"],
        }

    @app.get("/api/source-search")
    def search_original_sources(
        q: str = Query(min_length=1, max_length=500),
        top_k: int = Query(default=8, ge=1, le=30),
        source_id: str = Query(default="", max_length=64),
    ) -> Dict[str, Any]:
        """Search the original page text without requiring any LLM or Wiki claim."""
        if source_id and not re.fullmatch(r"[a-f0-9]{64}", source_id):
            raise HTTPException(status_code=422, detail="Invalid source ID")
        db = Database(config.db_path)
        try:
            matched = db.search_source_chunks(q, limit=top_k, source_id=source_id)
        finally:
            db.close()
        items = []
        for row in matched:
            page = int(row["page_number"])
            items.append({
                "source_id": row["source_id"], "title": row["title"],
                "filename": Path(str(row.get("original_name") or "")).name,
                "page_number": page,
                "locator": row["locator"], "char_start": row["char_start"],
                "char_end": row["char_end"], "excerpt": row["excerpt"],
                "source_hash_verified": row["source_hash_verified"], "parser_version": row["parser_version"],
                "parser_id": row.get("parser_id", ""), "section": row.get("section", ""),
                "evidence_key": row["evidence_key"], "evidence_type": "original_text",
                "evidence_url": _public_evidence(config, row)["evidence_url"],
                "file_url": f"/api/documents/{row['source_id']}/file?inline=true#page={page}",
            })
        return {"items": items, "total": len(items), "source_kind": "original_text"}

    @app.get("/api/search")
    def search_wiki(q: str = Query(min_length=1, max_length=500), top_k: int = Query(default=8, ge=1, le=20)) -> Dict[str, Any]:
        results = do_search(config, q, top_k=top_k)
        return {"items": [_public_search_result(config, item) for item in results], "total": len(results)}

    from ..research.runtime import ResearchRun
    from ..research.supervisor import deep_research_events

    active_research = {}

    def begin_research(request):
        run = ResearchRun(config, request.run_id)
        for key, prior in list(active_research.items()):
            if prior.finished.is_set() and prior.stop.is_set():
                active_research.pop(key, None)
        if run.id in active_research:
            raise HTTPException(409, "此研究任务正在运行")
        active_research[run.id] = run
        return run

    def release_research(run):
        run.stop.set()
        if run.finished.is_set() and active_research.get(run.id) is run:
            active_research.pop(run.id, None)

    @app.post("/api/ask/runs/{run_id}/cancel")
    async def cancel_research(run_id: UUID):
        run = active_research.get(str(run_id))
        if run is None:
            raise HTTPException(404, "此研究任务已经结束或不存在")
        run.stop.set()
        return {"run_id": run.id, "status": "cancelling"}

    async def ask_options(request):
        options = request.options()
        if request.context_wiki_keys or request.context_note_ids:
            from ..qa.selected_materials import resolve_materials
            if request.context_wiki_keys and request.evidence_scope == "raw":
                raise HTTPException(422, "仅论文原文模式不能添加 Wiki 辅助材料")
            try:
                options["selected_background"] = await run_in_threadpool(
                    resolve_materials, config, request.context_wiki_keys, request.context_note_ids, request.source_ids, get_wiki_page)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        return options

    async def research_events(request, http, run, options):
        try:
            async for item in deep_research_events(
                config, request.question, run=run, disconnected=http.is_disconnected, **options
            ):
                if item["event"] == "result":
                    item = {"event": "result", "data": _public_answer(config, item["data"], request.question)}
                yield item
        finally:
            release_research(run)

    def dispatch_research(request):
        if request.research_mode != "auto":
            return ("agents", "explicit") if request.research_mode == "deep" else ("direct", "explicit")
        from ..research.routing import research_route
        return research_route(
            request.question, source_ids=request.source_ids, evidence_scope=request.evidence_scope,
            experiment_ids=request.experiment_ids, evidence_strategy=request.evidence_strategy,
            evidence_selection=request.evidence_selection, semantic_verification=request.semantic_verification,
            evidence_sufficiency=request.evidence_sufficiency,
        )

    def route_metadata(request, result, route, reason):
        if request.research_mode == "auto":
            result = {**result, "research_route": route, "research_route_reason": reason}
        return result

    @app.post("/api/ask")
    async def ask(request: AskRequest, http: Request) -> Dict[str, Any]:
        options = await ask_options(request)
        route, reason = dispatch_research(request)
        if route == "agents":
            run = begin_research(request)
            async for item in research_events(request, http, run, options):
                if item["event"] == "result":
                    return route_metadata(request, item["data"], route, reason)
                if item["event"] == "error":
                    raise HTTPException(503, item["data"]["message"])
            raise HTTPException(409, "协同科研分析已停止")
        result = await run_in_threadpool(do_ask_with_metadata, config, request.question, **options)
        return _public_answer(config, route_metadata(request, result, route, reason), request.question)

    @app.post("/api/ask/stream")
    async def ask_stream(request: AskRequest, http: Request) -> StreamingResponse:
        def event(name: str, payload: Dict[str, Any]) -> str:
            return "event: " + name + "\ndata: " + json.dumps(payload, ensure_ascii=False) + "\n\n"

        options = await ask_options(request)
        route, reason = dispatch_research(request)
        route_status = {"stage": "research_route", "route": route, "reason": reason,
                        "message": "正在规划智能体协同取证" if route == "agents" else "正在按问题选择科研取证工具"}
        if route == "agents":
            run = begin_research(request)

            async def stream():
                try:
                    if request.research_mode == "auto":
                        yield event("status", route_status)
                    async for item in research_events(request, http, run, options):
                        payload = route_metadata(request, item["data"], route, reason) if item["event"] == "result" else item["data"]
                        yield event(item["event"], payload)
                finally:
                    release_research(run)

            return StreamingResponse(
                stream(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        def generate() -> Iterator[str]:
            if request.research_mode == "auto":
                yield event("status", route_status)
            yield event("status", {"stage": "retrieval", "message": {"hybrid": "正在检索 Wiki 与原文证据", "wiki": "正在检索 Wiki 证据", "raw": "正在检索论文原文"}[request.evidence_scope]})
            try:
                for item in do_answer_events(config, request.question, **options):
                    payload = item["data"]
                    if item["event"] == "result":
                        payload = route_metadata(request, payload, route, reason)
                    if item["event"] in {"sources", "result"}:
                        payload = _public_answer(config, payload, request.question)
                    yield event(item["event"], payload)
            except Exception:
                yield event("error", {"message": "回答流中断；请重新查询，未完成的回答不能作为结论。"})
        return StreamingResponse(generate(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/api/settings")
    def settings() -> Dict[str, Any]:
        llm = LLMClient(config.llm)
        chunking = config.retrieval.get("chunking") or {}
        rerank = config.retrieval.get("rerank") or {}
        return {
            "llm": {
                "provider": llm.provider,
                "model": llm.model,
                "base_url": llm.base_url,
                "configured": llm.enabled,
                "timeout_seconds": llm.timeout_seconds,
            },
            "qa": {"answer_policy": config.qa["answer_policy"], "augmented_variant": config.qa["augmented_variant"]},
            "wiki": {"language": config.wiki_language, "original_text_preserved": True,
                     "extraction_granularity": config.wiki_granularity},
            "parser": {"backend": config.parser.get("backend", "auto"), "available": available_parsers()},
            "credentials": {"stored_locally": bool(read_deepseek_key(config.root)),
                            "configured": llm.enabled},
            "retrieval": {
                "top_k": config.top_k,
                "graph_expansion": bool(config.retrieval.get("graph_expansion", True)),
                "vector_enabled": bool(config.vector_config.get("enabled", False)),
                "max_context_chars": int(config.retrieval.get("max_context_chars", 48000)),
                "chunking": chunk_settings(chunking),
                "fusion": fusion_settings(config.retrieval.get("fusion")),
                "rerank_enabled": rerank.get("enabled") is True,
                "rerank_configured": (llm.enabled if str(rerank.get("provider") or "").lower() == "llm"
                                      else bool(rerank.get("base_url") and rerank.get("model"))),
                "mmr_enabled": True,
                "parent_context_enabled": bool((config.retrieval.get("expansion") or {}).get("parent", True)),
            },
        }

    @app.post("/api/settings/deepseek-key")
    def store_deepseek_key(request: Request, payload: DeepSeekCredentialRequest) -> Dict[str, Any]:
        _check_local_settings_write(request)
        secret = payload.api_key.get_secret_value().strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]{8,512}", secret):
            raise HTTPException(status_code=422, detail="Invalid API key format")
        with _SETTINGS_LOCK:
            save_deepseek_key(config.root, secret)
            config.llm = {**config.llm, "provider": "deepseek",
                          "base_url": "https://api.deepseek.com",
                          "model": config.llm.get("model") if config.llm.get("provider") == "deepseek" else "deepseek-chat",
                          "api_key": secret}
        return {"ok": True, "configured": True, "stored_locally": True}

    @app.delete("/api/settings/deepseek-key")
    def clear_deepseek_key(request: Request) -> Dict[str, Any]:
        _check_local_settings_write(request)
        with _SETTINGS_LOCK:
            delete_deepseek_key(config.root)
            # Clearing a locally stored key does not revoke a provider credential,
            # nor does it clear a key explicitly supplied by the user's environment.
            config.llm = dict(load_config(config.root).llm)
        return {"ok": True, "configured": LLMClient(config.llm).enabled,
                "stored_locally": False}

    @app.post("/api/settings/test")
    def test_model_connection() -> Dict[str, Any]:
        llm = LLMClient(config.llm)
        if not llm.enabled:
            raise HTTPException(status_code=409, detail="The selected model provider has no configured API key")
        started = __import__("time").monotonic()
        try:
            response = llm.generate(
                "You are a connectivity probe. Return exactly OK.",
                "Reply exactly OK.",
                temperature=0,
            )
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {
            "ok": True,
            "provider": llm.provider,
            "model": llm.model,
            "latency_ms": round((__import__("time").monotonic() - started) * 1000),
            "response": response.strip()[:80],
        }

    @app.get("/")
    def index() -> FileResponse:
        index_path = STATIC_ROOT / "index.html"
        if not index_path.exists():
            raise HTTPException(status_code=503, detail="Web assets are not installed")
        return FileResponse(index_path)

    return app
