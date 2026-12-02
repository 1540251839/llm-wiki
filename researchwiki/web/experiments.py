"""Verified experiment tables for the existing document, Wiki and comparison views."""
import json
import re
from typing import Annotated, Literal
from pathlib import Path

from fastapi import HTTPException, Query, Response
from pydantic import BaseModel, Field

from ..extraction.experiments import checked_pdf, extract_tables, read_cache
from ..graph.experiment_comparison import compare_measurements
from ..graph.experiment_export import export_comparison
from ..graph.dimension_comparison import compare_dimensions
from ..index.database import Database
from ..parsing.tables import region_image
from ..wiki.manager import parse_frontmatter


class DimensionRequest(BaseModel):
    page_ids: list[Annotated[int, Field(gt=0)]] = Field(min_length=2, max_length=12)
    dimensions: list[Annotated[str, Field(min_length=1, max_length=60)]] = Field(min_length=1, max_length=6)


def register_experiment_routes(app, config, ingest_lock):
    def source(db, sid):
        if not re.fullmatch(r"[a-f0-9]{64}", sid):
            raise HTTPException(404, "找不到论文")
        paper = db.get_paper(sid)
        if not paper or paper["status"] == "DELETED":
            raise HTTPException(404, "找不到论文")
        path = Path(paper.get("raw_path") or "").resolve()
        if not path.is_file() or not path.is_relative_to((config.root / "raw" / "papers").resolve()):
            raise HTTPException(409, "论文原件不可用")
        return paper, path

    def snapshot(path, sid):
        try:
            return checked_pdf(path, sid)
        except (OSError, ValueError) as exc:
            raise HTTPException(409, "论文原件身份未通过核对") from exc

    def read_paper(sid):
        db = Database(config.db_path)
        try:
            return source(db, sid)
        finally:
            db.close()

    @app.get("/api/documents/{source_id}/experiments")
    def document_experiments(source_id: str):
        _, path = read_paper(source_id)
        content = snapshot(path, source_id)
        return {**read_cache(config.root, source_id, pdf_content=content), "is_pdf": path.suffix.lower() == ".pdf"}

    @app.post("/api/documents/{source_id}/experiments")
    def supplement_experiments(source_id: str):
        with ingest_lock:
            _, path = read_paper(source_id)
            if path.suffix.lower() != ".pdf":
                raise HTTPException(422, "表格定位需要 PDF 原件")
            try:
                return {**extract_tables(config.root, path, source_id), "is_pdf": True}
            except (OSError, RuntimeError, ValueError) as exc:
                raise HTTPException(409, "无法核对或解析 PDF 表格") from exc

    @app.get("/api/documents/{source_id}/experiments/{table_id}/region")
    def table_region(source_id: str, table_id: str, row: int = Query(default=-1, ge=-1),
                     column: int = Query(default=-1, ge=-1)):
        _, path = read_paper(source_id)
        content = snapshot(path, source_id)
        table = next((t for t in read_cache(config.root, source_id, pdf_content=content)["tables"] if t["table_id"] == table_id), None)
        if not table:
            raise HTTPException(404, "未找到对应的原文表格")
        cell = None
        if (row, column) != (-1, -1):
            if row < 0 or column < 0 or row >= len(table["rows"]) or column >= len(table["rows"][row]):
                raise HTTPException(404, "无效的表格单元格")
            cell = table["rows"][row][column]
            if not cell["bbox"]:
                raise HTTPException(404, "该单元格没有可靠坐标")
        return Response(region_image(content, table, cell), media_type="image/png",
                        headers={"Cache-Control": "no-store"})

    @app.post("/api/experiments/compare/dimensions")
    def dimension_matrix(payload: DimensionRequest):
        db = Database(config.db_path)
        try:
            db.conn.execute("BEGIN")
            source_ids = []
            for page_id in payload.page_ids:
                page = db.conn.execute("SELECT stable_id FROM wiki_pages WHERE id=? AND type='paper'", (page_id,)).fetchone()
                if not page or not re.fullmatch(r"paper:[a-f0-9]{64}", page["stable_id"] or ""):
                    raise HTTPException(404, "所选论文页已失效，请刷新后重选")
                source_ids.append(page["stable_id"][6:])
            return compare_dimensions(config, db, source_ids, payload.dimensions)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        finally:
            db.close()

    @app.get("/api/experiments/compare")
    def compare_experiments(page_ids: str = Query(max_length=150), choices: str = Query(default="", max_length=1100),
                            format: Literal["json", "csv", "latex"] = "json"):
        raw_ids = page_ids.split(",")
        if not 2 <= len(raw_ids) <= 12 or any(not re.fullmatch(r"[1-9]\d{0,9}", p) for p in raw_ids):
            raise HTTPException(422, "请指定 2 到 12 个论文 Wiki 页面")
        pages = list(dict.fromkeys(int(p) for p in raw_ids))
        if len(pages) != len(raw_ids):
            raise HTTPException(422, "请选择不同的论文")
        selections = choices.split(",") if choices else [""] * len(pages)
        if len(selections) != len(pages):
            raise HTTPException(422, "每篇论文应各对应一个实验选择")
        papers, selected = [], {}
        db = Database(config.db_path)
        try:
            for pk, choice in zip(pages, selections):
                page = db.get_wiki_page(pk)
                if not page or page["type"] != "paper":
                    raise HTTPException(404, "找不到论文 Wiki 页")
                sid = str(parse_frontmatter(page["content"]).get("source_hash") or "")
                paper, path = source(db, sid)
                content = snapshot(path, sid)
                selected[sid] = choice
                extraction = config.root / "data" / "extractions" / (sid + ".json")
                info = json.loads(extraction.read_bytes()) if extraction.is_file() else {}
                cached = read_cache(config.root, sid, pdf_content=content)
                papers.append({"source_id": sid, "title": paper["title"], "page_id": pk,
                               "available": cached["available"], "records": cached["records"],
                               "interpretation": {key: info.get(key) for key in ("research_problem", "methodology", "contributions")}
                               if info.get("source_hash") == sid else {}})
            result = compare_measurements(papers, selected)
            if format != "json":
                content, media_type, filename = export_comparison(result, format)
                return Response(content, media_type=media_type,
                                headers={"Content-Disposition": 'attachment; filename="' + filename + '"',
                                         "Cache-Control": "no-store"})
            return result
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        finally:
            db.close()
