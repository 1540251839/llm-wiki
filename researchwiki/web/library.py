"""Reader-owned metadata and read-only tags from compiled knowledge pages."""
from contextlib import closing
from pathlib import Path

import pymupdf
from typing import List, Literal, Optional

from fastapi import HTTPException
from pydantic import BaseModel, Field

from ..index.database import Database


ReadingState = Literal["unread", "reading", "studied", "organized"]


class LibraryUpdate(BaseModel):
    source_ids: List[str] = Field(min_length=1, max_length=100)
    reading_state: Optional[ReadingState] = None
    favorite: Optional[bool] = None
    add_tags: List[str] = Field(default_factory=list, max_length=30)
    remove_tags: List[str] = Field(default_factory=list, max_length=30)


class ReadingPosition(BaseModel):
    page: int = Field(ge=1, le=100000)
    total: int = Field(ge=1, le=100000)


def metadata(db, source_ids):
    values = {sid: {"reading_state": "unread", "favorite": False, "last_page": 0,
                    "total_pages": 0, "tags": [], "knowledge_tags": []} for sid in source_ids}
    if not values:
        return values
    ids = tuple(values)
    params = ",".join("?" for _ in ids)
    for row in db.conn.execute(f"SELECT * FROM paper_reading WHERE source_id IN ({params})", ids):
        values[row["source_id"]].update(reading_state=row["reading_state"], favorite=bool(row["favorite"]),
                                        last_page=row["last_page"], total_pages=row["total_pages"])
    for row in db.conn.execute(f"SELECT source_id,tag FROM paper_tags WHERE source_id IN ({params}) ORDER BY tag", ids):
        values[row["source_id"]]["tags"].append(row["tag"])
    for row in db.conn.execute(
        f"""SELECT DISTINCT ps.source_id,w.id,w.stable_id,w.title,w.type FROM page_sources ps
            JOIN wiki_pages w ON w.id=ps.page_id WHERE ps.source_id IN ({params})
            AND w.type IN ('topic','dataset','method') ORDER BY w.type,w.title""", ids):
        values[row["source_id"]]["knowledge_tags"].append(
            {key: row[key] for key in ("id", "stable_id", "type", "title")})
    return values


def register_library_routes(app, config):
    @app.patch("/api/library/papers")
    def update_library(body: LibraryUpdate):
        ids = list(dict.fromkeys(body.source_ids))
        adds = list(dict.fromkeys(t.strip() for t in body.add_tags))
        removes = list(dict.fromkeys(t.strip() for t in body.remove_tags))
        if any(not t or len(t) > 80 for t in adds + removes):
            raise HTTPException(422, "标签长度应为 1–80 个字符")
        if {t.casefold() for t in adds} & {t.casefold() for t in removes}:
            raise HTTPException(422, "同一标签不能同时添加和移除")
        with closing(Database(config.db_path)) as db, db.conn:
            db.conn.execute("BEGIN IMMEDIATE")
            for sid in ids:
                require_paper(db, sid)
                db.conn.execute("INSERT OR IGNORE INTO paper_reading(source_id) VALUES (?)", (sid,))
                if body.reading_state is not None:
                    db.conn.execute("UPDATE paper_reading SET reading_state=? WHERE source_id=?", (body.reading_state, sid))
                if body.favorite is not None:
                    db.conn.execute("UPDATE paper_reading SET favorite=? WHERE source_id=?", (int(body.favorite), sid))
                db.conn.executemany("INSERT OR IGNORE INTO paper_tags(source_id,tag) VALUES (?,?)", [(sid, t) for t in adds])
                db.conn.executemany("DELETE FROM paper_tags WHERE source_id=? AND tag=?", [(sid, t) for t in removes])
        return {"updated": len(ids)}

    @app.put("/api/documents/{source_id}/reading-position")
    def save_position(source_id: str, body: ReadingPosition):
        if body.page > body.total:
            raise HTTPException(422, "阅读位置超出总页数")
        with closing(Database(config.db_path)) as db, db.conn:
            paper = require_paper(db, source_id)
            stored = db.conn.execute("SELECT total_pages FROM paper_reading WHERE source_id=?", (source_id,)).fetchone()
            if not stored or stored["total_pages"] != body.total:
                path = Path(paper.get("raw_path") or "").resolve()
                if path.suffix.lower() != ".pdf" or not path.is_relative_to((config.root/"raw"/"papers").resolve()):
                    raise HTTPException(422, "PDF 阅读位置无效")
                try:
                    with pymupdf.open(path) as doc:
                        if len(doc) != body.total:
                            raise HTTPException(422, "总页数与原件不一致")
                except (OSError, RuntimeError) as exc:
                    raise HTTPException(409, "无法读取 PDF 原件") from exc
            db.conn.execute("""INSERT INTO paper_reading(source_id,reading_state,last_page,total_pages)
                            VALUES (?,'reading',?,?) ON CONFLICT(source_id) DO UPDATE SET
                            last_page=excluded.last_page,total_pages=excluded.total_pages,
                            reading_state=CASE WHEN paper_reading.reading_state='unread' THEN 'reading'
                            ELSE paper_reading.reading_state END""", (source_id, body.page, body.total))
        return {"page": body.page, "total": body.total}


def require_paper(db, source_id):
    paper = db.get_paper(source_id)
    if not paper or paper["status"] == "DELETED":
        raise HTTPException(404, "找不到本库论文")
    return paper
