from __future__ import annotations

import json
import hashlib
import re
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from ..wiki.manager import WikiManager, normalize_name, parse_frontmatter, wiki_links
from ..wiki.markup import compiler_plain_text
from .source_text import source_chunks, chunk_settings, chunker_identity


_CJK_TOKEN = re.compile(r"[\u3400-\u9fff]+")
_LATIN_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
_QUERY_EXPANSIONS = (
    (("标签噪声", "噪声标签"), ("label noise", "noisy label")),
    (("噪声", "噪音"), ("noise", "noisy")),
    (("法律检索", "案例检索", "案件检索"), ("legal case retrieval", "case retrieval")),
    (("不确定性",), ("uncertainty", "evidential")),
    (("数据集",), ("dataset", "benchmark")),
    (("方法",), ("method", "approach")),
)


def _fallback_search_terms(query: str) -> List[str]:
    """Create lexical FTS terms for queries containing continuous CJK text.

    SQLite's default FTS5 tokenizer does not segment Chinese text.  Keep this
    as retrieval-only logic: it does not infer paper content or create Wiki
    pages.  Overlapping 2–4 character fragments let a natural-language
    question match terms such as ``方法`` and ``数据集`` already present in a
    generated page.
    """
    terms: List[str] = []
    seen = set()
    for token in _LATIN_TOKEN.findall(query):
        lowered = token.lower()
        if lowered not in seen:
            terms.append(lowered)
            seen.add(lowered)
    for run in _CJK_TOKEN.findall(query):
        if len(run) < 2:
            continue
        for width in (4, 3, 2):
            if len(run) < width:
                continue
            for start in range(len(run) - width + 1):
                term = run[start:start + width]
                if term not in seen:
                    terms.append(term)
                    seen.add(term)
    for triggers, expansions in _QUERY_EXPANSIONS:
        if any(trigger in query for trigger in triggers):
            for term in expansions:
                if term not in seen:
                    terms.append(term)
                    seen.add(term)
    return terms


def _source_terms(query):
    # Keep symbols that identify technologies. Treat outer question punctuation as syntax.
    text = re.sub(r"\s+", " ", query).strip(" \t\r\n，。！？、；：,.!?;:()（）[]【】“”‘’")
    exact = re.findall(r"[A-Za-z][A-Za-z0-9_-]*(?:\+\+|#)|[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)+", text)
    terms = list(dict.fromkeys([*(t.lower() for t in exact), *_fallback_search_terms(text)]))
    return text, [t for t in terms if t != "c" or not any(term.lower() in {"c++", "c#"} for term in exact)]


def _fts_quote(term: str) -> str:
    return '"' + term.replace('"', '""') + '"'


def _is_placeholder_page(content: str) -> bool:
    """Exclude pages produced by an incomplete/failed extraction from retrieval."""
    return (
        "作者：Unknown" in content
        and "未识别到摘要" in content
        and "None identified" in content
    )


def _stable_page_id(front: dict, kind: str) -> Optional[str]:
    """Only a typed compiler identity can outlive an index row or a page title."""
    key = front.get("id")
    if not isinstance(key, str) or front.get("type") != kind:
        return None
    if kind == "paper" and re.fullmatch(r"paper:[0-9a-f]{64}", key):
        return key if front.get("source_hash") == key[6:] else None
    if kind in {"method", "dataset", "topic"} and re.fullmatch(kind + ":[0-9a-f]{16}", key):
        return key if front.get("canonical_id", key) == key else None
    return None


class IngestJobConflict(ValueError):
    """A source already has a different active processing request."""


class Database:
    def __init__(self, path: Union[str, Path], *, readonly: bool = False):
        self.path = Path(path)
        if readonly:
            self.conn = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.conn = sqlite3.connect(str(self.path))
        self.conn.row_factory = sqlite3.Row
        self.conn.create_function("normalize_name", 1, lambda value: normalize_name(str(value or "")), deterministic=True)
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.execute("PRAGMA foreign_keys=ON")
        if readonly:
            tables = {row[0] for row in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.fts_available = "wiki_fts" in tables
            self.source_fts_available = "source_chunks_fts" in tables
            self.library_id = self.conn.execute("SELECT value FROM workspace_meta WHERE key='library_id'").fetchone()[0]
            return
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.fts_available = True
        self.source_fts_available = True
        self._init_schema()

    def close(self) -> None:
        self.conn.close()

    def _init_schema(self) -> None:
        self.conn.executescript("""
        CREATE TABLE IF NOT EXISTS workspace_meta (
          key TEXT PRIMARY KEY, value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS papers (
          id TEXT PRIMARY KEY, title TEXT NOT NULL, authors TEXT, year INTEGER,
          source_path TEXT, raw_path TEXT, status TEXT NOT NULL,
          error_message TEXT, created_at TEXT, updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS paper_reading (
          source_id TEXT PRIMARY KEY REFERENCES papers(id) ON DELETE CASCADE,
          reading_state TEXT NOT NULL DEFAULT 'unread', favorite INTEGER NOT NULL DEFAULT 0,
          last_page INTEGER NOT NULL DEFAULT 0, total_pages INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS paper_tags (
          source_id TEXT NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
          tag TEXT NOT NULL COLLATE NOCASE, PRIMARY KEY(source_id, tag)
        );
        CREATE TABLE IF NOT EXISTS wiki_pages (
          id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
          type TEXT NOT NULL, path TEXT NOT NULL UNIQUE,
          created_at TEXT, updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS links (
          source_id INTEGER NOT NULL, target_id INTEGER NOT NULL,
          relation TEXT NOT NULL, UNIQUE(source_id, target_id, relation)
        );
        CREATE TABLE IF NOT EXISTS aliases (
          entity_id INTEGER NOT NULL, alias TEXT NOT NULL,
          UNIQUE(entity_id, alias)
        );
        CREATE TABLE IF NOT EXISTS chunks (
          id INTEGER PRIMARY KEY AUTOINCREMENT, page_id INTEGER NOT NULL,
          content TEXT NOT NULL, source TEXT
        );
        CREATE TABLE IF NOT EXISTS source_chunks (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          source_id TEXT NOT NULL,
          page_number INTEGER NOT NULL,
          chunk_index INTEGER NOT NULL,
          char_start INTEGER NOT NULL,
          char_end INTEGER NOT NULL,
          content TEXT NOT NULL,
          UNIQUE(source_id, page_number, chunk_index)
        );
        CREATE TABLE IF NOT EXISTS source_parent_chunks (
          source_id TEXT NOT NULL, page_number INTEGER NOT NULL, parent_index INTEGER NOT NULL,
          char_start INTEGER NOT NULL, char_end INTEGER NOT NULL,
          content TEXT NOT NULL, chunker_version TEXT NOT NULL,
          PRIMARY KEY(source_id,page_number,parent_index)
        );
        CREATE INDEX IF NOT EXISTS idx_source_parents_source ON source_parent_chunks(source_id);
        CREATE TABLE IF NOT EXISTS source_chunk_index_state (
          source_id TEXT PRIMARY KEY, chunker_version TEXT NOT NULL,
          parser_id TEXT NOT NULL, parser_version TEXT NOT NULL,
          source_hash TEXT NOT NULL, chunk_count INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sources (
          id TEXT PRIMARY KEY, sha256 TEXT NOT NULL UNIQUE,
          original_name TEXT NOT NULL, original_path TEXT,
          raw_path TEXT, media_type TEXT, size_bytes INTEGER,
          created_at TEXT, updated_at TEXT, deleted_at TEXT
        );
        CREATE TABLE IF NOT EXISTS ingest_jobs (
          id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT NOT NULL,
          source_path TEXT NOT NULL, status TEXT NOT NULL,
          stage TEXT NOT NULL DEFAULT 'QUEUED', quality_mode TEXT NOT NULL DEFAULT 'standard',
          attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 3,
          error_message TEXT, created_at TEXT, updated_at TEXT,
          started_at TEXT, finished_at TEXT
        );
        CREATE TABLE IF NOT EXISTS page_sources (
          page_id INTEGER NOT NULL, source_id TEXT NOT NULL,
          source_path TEXT, locator TEXT, page_number INTEGER,
          section TEXT, evidence_text TEXT, char_start INTEGER, char_end INTEGER,
          created_at TEXT,
          PRIMARY KEY(page_id, source_id)
        );
        CREATE TABLE IF NOT EXISTS page_evidence (
          page_id INTEGER NOT NULL, claim_id TEXT NOT NULL, source_id TEXT NOT NULL,
          source_path TEXT, locator TEXT, page_number INTEGER, paragraph INTEGER,
          char_start INTEGER, char_end INTEGER, evidence_text TEXT, confidence TEXT,
          verification_status TEXT, PRIMARY KEY(page_id,claim_id)
        );
        CREATE TABLE IF NOT EXISTS reviews (
          id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT,
          page_id INTEGER, page_path TEXT, kind TEXT NOT NULL,
          severity TEXT NOT NULL DEFAULT 'warning', message TEXT NOT NULL,
          details TEXT, status TEXT NOT NULL DEFAULT 'OPEN',
          created_at TEXT, updated_at TEXT, resolved_at TEXT
        );
        CREATE TABLE IF NOT EXISTS embeddings (
          page_id INTEGER PRIMARY KEY, model TEXT NOT NULL,
          dimensions INTEGER NOT NULL, vector TEXT NOT NULL,
          content_hash TEXT NOT NULL, updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS graph_nodes (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, type TEXT NOT NULL,
          page_id INTEGER, source_id TEXT, path TEXT, source_doc TEXT,
          page_number INTEGER NOT NULL DEFAULT 0,
          char_start INTEGER NOT NULL DEFAULT 0,
          char_end INTEGER NOT NULL DEFAULT 0,
          confidence TEXT NOT NULL DEFAULT 'metadata_exact',
          created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS graph_edges (
          id TEXT PRIMARY KEY, source TEXT NOT NULL, target TEXT NOT NULL,
          relation TEXT NOT NULL, semantic TEXT NOT NULL,
          doc_id TEXT, page_number INTEGER NOT NULL DEFAULT 0,
          evidence TEXT, created_at TEXT,
          UNIQUE(source,target,semantic)
        );
        CREATE TABLE IF NOT EXISTS graph_runs (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          generated_at TEXT NOT NULL, node_count INTEGER NOT NULL,
          edge_count INTEGER NOT NULL, digest TEXT NOT NULL
        );
        -- Research notes are private, editable reading artifacts. They never
        -- enter Wiki FTS, verified Claim tables, or the research graph.
        CREATE TABLE IF NOT EXISTS research_notes (
          id TEXT PRIMARY KEY, title TEXT NOT NULL, content TEXT NOT NULL,
          origin TEXT NOT NULL CHECK(origin IN ('ai','human')),
          question TEXT NOT NULL DEFAULT '', original_answer TEXT NOT NULL DEFAULT '',
          evidence_refs TEXT NOT NULL DEFAULT '[]',
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_research_notes_updated ON research_notes(updated_at DESC);
        CREATE TABLE IF NOT EXISTS research_note_pages (
          note_id TEXT NOT NULL REFERENCES research_notes(id) ON DELETE CASCADE,
          stable_id TEXT NOT NULL, title TEXT NOT NULL, type TEXT NOT NULL,
          PRIMARY KEY(note_id, stable_id)
        );
        CREATE TABLE IF NOT EXISTS research_note_suggestions (
          id TEXT PRIMARY KEY, note_id TEXT NOT NULL REFERENCES research_notes(id) ON DELETE CASCADE,
          entity_id TEXT NOT NULL, point_id TEXT NOT NULL, preview_token TEXT NOT NULL,
          note_digest TEXT NOT NULL, preview_json TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_note_suggestions ON research_note_suggestions(note_id);
        CREATE INDEX IF NOT EXISTS idx_note_pages_by_page ON research_note_pages(stable_id, note_id);
        CREATE INDEX IF NOT EXISTS idx_pages_type ON wiki_pages(type);
        CREATE INDEX IF NOT EXISTS idx_aliases_alias ON aliases(alias);
        CREATE INDEX IF NOT EXISTS idx_sources_sha256 ON sources(sha256);
        CREATE INDEX IF NOT EXISTS idx_source_chunks_source ON source_chunks(source_id,page_number);
        CREATE INDEX IF NOT EXISTS idx_jobs_status ON ingest_jobs(status, created_at);
        CREATE INDEX IF NOT EXISTS idx_jobs_source ON ingest_jobs(source_id, created_at);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_one_active_source
          ON ingest_jobs(source_id) WHERE status IN ('PENDING','RUNNING','PAUSED');
        CREATE INDEX IF NOT EXISTS idx_page_sources_source ON page_sources(source_id, page_id);
        CREATE INDEX IF NOT EXISTS idx_reviews_status ON reviews(status, created_at);
        CREATE INDEX IF NOT EXISTS idx_graph_nodes_type ON graph_nodes(type,name);
        CREATE INDEX IF NOT EXISTS idx_graph_edges_semantic ON graph_edges(semantic,source,target);
        """)
        self.conn.execute("INSERT OR IGNORE INTO workspace_meta(key,value) VALUES('library_id',?)", (uuid.uuid4().hex,))
        self.library_id = str(self.conn.execute("SELECT value FROM workspace_meta WHERE key='library_id'").fetchone()[0])
        paper_columns = {str(row[1]) for row in self.conn.execute("PRAGMA table_info(papers)")}
        job_columns = {str(row[1]) for row in self.conn.execute("PRAGMA table_info(ingest_jobs)")}
        for name, kind in (("progress", "TEXT NOT NULL DEFAULT '{}'"), ("stage_timings", "TEXT NOT NULL DEFAULT '{}'"),
                           ("force_refresh", "INTEGER NOT NULL DEFAULT 0"), ("operation", "TEXT NOT NULL DEFAULT 'ingest'"),
                           ("focus", "TEXT NOT NULL DEFAULT ''")):
            if name not in job_columns:
                self.conn.execute("ALTER TABLE ingest_jobs ADD COLUMN " + name + " " + kind)
        page_columns = {str(row[1]) for row in self.conn.execute("PRAGMA table_info(wiki_pages)")}
        if "content_hash" not in page_columns:
            self.conn.execute("ALTER TABLE wiki_pages ADD COLUMN content_hash TEXT")
        if "stable_id" not in page_columns:
            self.conn.execute("ALTER TABLE wiki_pages ADD COLUMN stable_id TEXT")
            # PR #19 databases already have active Wiki rows. Restore their
            # identities from indexed Markdown without recompiling the library.
            for row in self.conn.execute("SELECT p.id,p.type,c.content FROM wiki_pages p JOIN chunks c ON c.page_id=p.id"):
                key = _stable_page_id(parse_frontmatter(row["content"] or ""), row["type"])
                if key:
                    self.conn.execute("UPDATE wiki_pages SET stable_id=? WHERE id=?", (key, row["id"]))
            self._clear_ambiguous_page_ids()
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_wiki_pages_stable_id ON wiki_pages(stable_id)")
        source_chunk_columns = {str(row[1]) for row in self.conn.execute("PRAGMA table_info(source_chunks)")}
        for name in ("source_hash", "parser_version", "page_digest"):
            if name not in source_chunk_columns:
                self.conn.execute("ALTER TABLE source_chunks ADD COLUMN " + name + " TEXT NOT NULL DEFAULT ''")
        for name, kind in (
            ("parser_id", "TEXT NOT NULL DEFAULT ''"),
            ("chunker_version", "TEXT NOT NULL DEFAULT ''"),
            ("section", "TEXT NOT NULL DEFAULT ''"),
            ("parent_index", "INTEGER"),
            ("parent_char_start", "INTEGER"), ("parent_char_end", "INTEGER"),
            ("parent_content", "TEXT NOT NULL DEFAULT ''"),
            ("context_header", "TEXT NOT NULL DEFAULT ''"),
            ("splitter_tier", "TEXT NOT NULL DEFAULT 'legacy'"),
            ("previous_chunk_index", "INTEGER"), ("next_chunk_index", "INTEGER"),
        ):
            if name not in source_chunk_columns:
                self.conn.execute("ALTER TABLE source_chunks ADD COLUMN " + name + " " + kind)
        if "error_message" not in paper_columns:
            self.conn.execute("ALTER TABLE papers ADD COLUMN error_message TEXT")
        page_source_columns = {str(row[1]) for row in self.conn.execute("PRAGMA table_info(page_sources)")}
        for name, kind in (
            ("page_number", "INTEGER"),
            ("section", "TEXT"),
            ("evidence_text", "TEXT"),
            ("char_start", "INTEGER"),
            ("char_end", "INTEGER"),
            ("paragraph", "INTEGER"),
            ("confidence", "TEXT"),
        ):
            if name not in page_source_columns:
                self.conn.execute("ALTER TABLE page_sources ADD COLUMN " + name + " " + kind)
        for table in ("page_sources", "page_evidence"):
            columns = {str(row[1]) for row in self.conn.execute("PRAGMA table_info(" + table + ")")}
            for name in ("parser_id", "parser_version"):
                if name not in columns:
                    self.conn.execute("ALTER TABLE " + table + " ADD COLUMN " + name + " TEXT NOT NULL DEFAULT ''")
        note_columns = {r[1] for r in self.conn.execute("PRAGMA table_info(research_notes)")}
        if "note_kind" not in note_columns:
            self.conn.execute("ALTER TABLE research_notes ADD COLUMN note_kind TEXT NOT NULL DEFAULT 'interpretation'")
        if "research_mode" not in note_columns:
            self.conn.execute("ALTER TABLE research_notes ADD COLUMN research_mode TEXT NOT NULL DEFAULT 'normal'")
        edge_columns = {str(row[1]) for row in self.conn.execute("PRAGMA table_info(graph_edges)")}
        for name, kind in (("locator", "TEXT"), ("char_start", "INTEGER"), ("char_end", "INTEGER"), ("confidence", "TEXT")):
            if name not in edge_columns:
                self.conn.execute("ALTER TABLE graph_edges ADD COLUMN " + name + " " + kind)
        self.conn.execute(
            """INSERT OR IGNORE INTO sources(
                   id,sha256,original_name,original_path,raw_path,media_type,size_bytes,created_at,updated_at
               )
               SELECT id,id,
                      CASE WHEN source_path IS NULL OR source_path='' THEN id ELSE source_path END,
                      source_path,raw_path,'',NULL,created_at,updated_at
               FROM papers"""
        )
        for row in self.conn.execute("SELECT id,original_name FROM sources"):
            original_name = str(row["original_name"] or "")
            basename = Path(original_name).name
            if basename and basename != original_name:
                self.conn.execute("UPDATE sources SET original_name=? WHERE id=?", (basename, row["id"]))
        try:
            self.conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS wiki_fts USING fts5(title, type, path, content, page_id UNINDEXED)")
        except sqlite3.OperationalError:
            self.fts_available = False
        try:
            source_fts_existed = self.conn.execute("SELECT 1 FROM sqlite_master WHERE name='source_chunks_fts'").fetchone()
            self.conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS source_chunks_fts USING fts5("
                "content, content='source_chunks', content_rowid='id')"
            )
            if not source_fts_existed:
                self.conn.execute("INSERT INTO source_chunks_fts(source_chunks_fts) VALUES('rebuild')")
        except sqlite3.OperationalError:
            self.source_fts_available = False
        self.conn.commit()

    def upsert_paper(self, paper_id: str, title: str, authors: List[str], year: Optional[int], source_path: str, raw_path: str, status: str, error_message: str = "") -> None:
        self.conn.execute("""INSERT INTO papers(id,title,authors,year,source_path,raw_path,status,error_message,created_at,updated_at)
          VALUES(?,?,?,?,?,?,?,?,datetime('now'),datetime('now'))
          ON CONFLICT(id) DO UPDATE SET title=excluded.title,authors=excluded.authors,year=excluded.year,
          source_path=excluded.source_path,
          raw_path=CASE WHEN excluded.raw_path='' THEN papers.raw_path ELSE excluded.raw_path END,
          status=excluded.status,error_message=excluded.error_message,updated_at=datetime('now')""",
          (paper_id, title, json.dumps(authors, ensure_ascii=False), year, source_path, raw_path, status, error_message))
        self.conn.commit()

    def update_paper_status(self, paper_id: str, status: str, error_message: str = "") -> None:
        self.conn.execute(
            "UPDATE papers SET status=?, error_message=?, updated_at=datetime('now') WHERE id=?",
            (status, error_message, paper_id),
        )
        self.conn.commit()

    def register_source(
        self,
        source_id: str,
        original_path: str,
        raw_path: str,
        media_type: str = "",
        size_bytes: Optional[int] = None,
    ) -> None:
        original_name = Path(original_path).name or source_id
        self.conn.execute(
            """INSERT INTO sources(
                   id,sha256,original_name,original_path,raw_path,media_type,size_bytes,
                   created_at,updated_at,deleted_at
               ) VALUES(?,?,?,?,?,?,?,datetime('now'),datetime('now'),NULL)
               ON CONFLICT(id) DO UPDATE SET
                 original_name=excluded.original_name,
                 original_path=excluded.original_path,
                 raw_path=CASE WHEN excluded.raw_path='' THEN sources.raw_path ELSE excluded.raw_path END,
                 media_type=CASE WHEN excluded.media_type='' THEN sources.media_type ELSE excluded.media_type END,
                 size_bytes=COALESCE(excluded.size_bytes,sources.size_bytes),
                 updated_at=datetime('now'),deleted_at=NULL""",
            (source_id, source_id, original_name, original_path, raw_path, media_type, size_bytes),
        )
        self.conn.commit()

    def count_source_chunks(self, source_id: str) -> int:
        return int(self.conn.execute(
            "SELECT count(*) FROM source_chunks WHERE source_id=?", (source_id,)
        ).fetchone()[0])

    def source_index_current(self, source_id: str, chunk_config: Optional[Dict[str, Any]] = None,
                             parser_id: str = "") -> bool:
        """Old unversioned indexes remain readable but need an offline rebuild."""
        state = self.conn.execute("SELECT * FROM source_chunk_index_state WHERE source_id=?", (source_id,)).fetchone()
        source = self.get_source(source_id)
        if not state or not source or source.get("deleted_at"):
            return False
        from ..parsing.registry import parser_for_path
        try:
            parser = parser_for_path(str(source.get("raw_path") or ""), parser_id or None)
        except ValueError:
            return False
        return (state["chunker_version"] == chunker_identity(chunk_config)
                and state["parser_id"] == parser.name and state["parser_version"] == parser.version
                and state["source_hash"] == source["sha256"]
                and state["chunk_count"] == self.count_source_chunks(source_id))

    def index_source_chunks(self, source_id: str, pages: Iterable[Any], parser_version: str = "",
                            chunk_config: Optional[Dict[str, Any]] = None, blocks: Optional[Iterable[Any]] = None,
                            parser_id: str = "") -> int:
        """Replace one source's exact page slices (never calls an LLM).

        A separate source index is deliberately independent of generated Wiki
        pages. Deep enrichment cannot silently hide unquoted source content.
        """
        pages = list(pages)
        settings = chunk_settings(chunk_config)
        entries = list(source_chunks(pages, **settings, blocks=list(blocks or [])))
        from ..parsing.registry import parser_for_path
        source = self.get_source(source_id)
        raw = Path(str((source or {}).get("raw_path") or ""))
        parser = parser_for_path(raw, parser_id or None)
        parser_id = parser.name
        parser_version = parser_version or parser.version
        if parser_version != parser.version:
            raise ValueError("The indexed parser version does not match the selected parser")
        source_hash = str((source or {}).get("sha256") or source_id)
        if not raw.is_file() or hashlib.sha256(raw.read_bytes()).hexdigest() != source_hash:
            raise ValueError("Source original is missing or its hash changed")
        digests = {int(page.number): hashlib.sha256(str(page.text or "").encode("utf-8")).hexdigest() for page in pages}
        if len(entries) > 20000:
            raise ValueError("Source exceeds the 20000 chunk index limit")
        parents: Dict[tuple, tuple] = {}
        for item in entries:
            key = (int(item["page_number"]), int(item["parent_index"]))
            value = (int(item["parent_char_start"]), int(item["parent_char_end"]),
                     str(item["parent_content"]), str(item["chunker_version"]))
            if key in parents and parents[key] != value:
                raise ValueError("Inconsistent parent metadata for one source")
            parents[key] = value
        with self.conn:
            previous = self.conn.execute(
                "SELECT id,content FROM source_chunks WHERE source_id=?", (source_id,)
            ).fetchall()
            if self.source_fts_available:
                for row in previous:
                    self.conn.execute(
                        "INSERT INTO source_chunks_fts(source_chunks_fts,rowid,content) VALUES('delete',?,?)",
                        (row["id"], row["content"]),
                    )
            self.conn.execute("DELETE FROM source_chunks WHERE source_id=?", (source_id,))
            self.conn.execute("DELETE FROM source_parent_chunks WHERE source_id=?", (source_id,))
            for (page_number, parent_index), (start, end, content, version) in parents.items():
                self.conn.execute(
                    """INSERT INTO source_parent_chunks
                       (source_id,page_number,parent_index,char_start,char_end,content,chunker_version)
                       VALUES(?,?,?,?,?,?,?)""",
                    (source_id, page_number, parent_index, start, end, content, version),
                )
            for item in entries:
                cursor = self.conn.execute(
                    """INSERT INTO source_chunks(source_id,page_number,chunk_index,char_start,char_end,content,
                       source_hash,parser_version,page_digest,parser_id,chunker_version,section,parent_index,
                       parent_char_start,parent_char_end,parent_content,previous_chunk_index,next_chunk_index,
                       context_header,splitter_tier)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (source_id, item["page_number"], item["chunk_index"],
                     item["char_start"], item["char_end"], item["content"], source_hash,
                     parser_version, digests[item["page_number"]], parser_id, item["chunker_version"],
                     item["section"], item["parent_index"], item["parent_char_start"], item["parent_char_end"],
                     item["parent_content"], item["previous_chunk_index"], item["next_chunk_index"],
                     item.get("context_header", ""), item.get("splitter_tier", "legacy")),
                )
                if self.source_fts_available:
                    self.conn.execute(
                        "INSERT INTO source_chunks_fts(rowid,content) VALUES(?,?)",
                        (cursor.lastrowid, item["content"]),
                    )
            self.conn.execute("""INSERT OR REPLACE INTO source_chunk_index_state
                (source_id,chunker_version,parser_id,parser_version,source_hash,chunk_count) VALUES(?,?,?,?,?,?)""",
                (source_id, chunker_identity(settings), parser_id, parser_version, source_hash, len(entries)))
        return len(entries)

    def delete_source_chunks(self, source_id: str) -> None:
        with self.conn:
            rows = self.conn.execute(
                "SELECT id,content FROM source_chunks WHERE source_id=?", (source_id,)
            ).fetchall()
            if self.source_fts_available:
                for row in rows:
                    self.conn.execute(
                        "INSERT INTO source_chunks_fts(source_chunks_fts,rowid,content) VALUES('delete',?,?)",
                        (row["id"], row["content"]),
                    )
            self.conn.execute("DELETE FROM source_chunks WHERE source_id=?", (source_id,))
            self.conn.execute("DELETE FROM source_parent_chunks WHERE source_id=?", (source_id,))
            self.conn.execute("DELETE FROM source_chunk_index_state WHERE source_id=?", (source_id,))
            if self.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_embeddings'").fetchone():
                self.conn.execute("DELETE FROM source_embeddings WHERE source_id=?", (source_id,))

    def source_parent_matches(self, child: Dict[str, Any]) -> bool:
        """Check independent parent identity; callers still verify source slices."""
        if not isinstance(child.get("parent_index"), int):
            return False
        try:
            parent = self.conn.execute(
                """SELECT char_start,char_end,content,chunker_version FROM source_parent_chunks
                   WHERE source_id=? AND page_number=? AND parent_index=?""",
                (child.get("source_id"), child.get("page_number"), child["parent_index"]),
            ).fetchone()
        except sqlite3.DatabaseError:
            return False
        return bool(parent is not None and parent["char_start"] == child.get("parent_char_start")
                    and parent["char_end"] == child.get("parent_char_end")
                    and parent["content"] == child.get("parent_content")
                    and parent["chunker_version"] == child.get("chunker_version"))

    def _validated_source_chunk(self, row: Dict[str, Any], cache: Dict[Any, Any]) -> Dict[str, Any]:
        item = dict(row)
        # A source-chunk SQLite id is never a Wiki page id.
        item.pop("id", None)
        source_id = str(item.get("source_id") or "")
        parser_id = str(item.get("parser_id") or "")
        key = (source_id, parser_id)
        if key not in cache:
            try:
                raw = Path(str(item.get("raw_path") or ""))
                if not raw.is_file() or hashlib.sha256(raw.read_bytes()).hexdigest() != str(item.get("sha256") or ""):
                    cache[key] = None
                else:
                    from ..parsing.pdf import parse_file
                    parsed = parse_file(raw, backend=parser_id or None)
                    cache[key] = ({int(page.number): page.text for page in parsed.pages}, parsed.parser_version)
            except (OSError, ValueError, RuntimeError):
                cache[key] = None
        original = cache[key]
        if original is None or item.get("source_hash") != item.get("sha256") or item.get("parser_version") != original[1]:
            return {}
        page_text = original[0].get(int(item["page_number"]), "")
        start, end = int(item["char_start"]), int(item["char_end"])
        if not 0 <= start < end <= len(page_text) or page_text[start:end] != item.get("content"):
            return {}
        if hashlib.sha256(page_text.encode("utf-8")).hexdigest() != item.get("page_digest"):
            return {}
        first, last = item.get("parent_char_start"), item.get("parent_char_end")
        parent_ok = (isinstance(first, int) and isinstance(last, int) and
                     0 <= first <= start < end <= last <= len(page_text) and
                     page_text[first:last] == item.get("parent_content")
                     and self.source_parent_matches(item))
        if parent_ok:
            item["parent_chunk_id"] = f"{source_id}:{item['page_number']}:{item['parent_index']}"
        if not parent_ok:
            # Preserve the exact, independently verified child but refuse
            # parent expansion if either source or parent-table data disagrees.
            item.update(parent_index=None, parent_char_start=None, parent_char_end=None,
                        parent_content="", parent_chunk_id="")
        item["source_hash_verified"] = True
        item["evidence_text"] = item["content"]
        item["locator"] = f"page:{item['page_number']}#chars={start}-{end}"
        return item

    def source_chunk_context(self, source_id: str, page_number: int, chunk_index: int) -> Dict[str, Any]:
        """Return a verified child/parent plus at most two same-page neighbors."""
        rows = self.conn.execute("""SELECT c.*,p.title,s.original_name,s.raw_path,s.sha256
            FROM source_chunks c JOIN sources s ON s.id=c.source_id LEFT JOIN papers p ON p.id=c.source_id
            WHERE c.source_id=? AND c.page_number=? AND c.chunk_index BETWEEN ? AND ?
            AND s.deleted_at IS NULL AND COALESCE(p.status,'')<>'DELETED' ORDER BY c.chunk_index""",
            (source_id, page_number, max(0, chunk_index - 1), chunk_index + 1)).fetchall()
        cache: Dict[Any, Any] = {}
        values = [self._validated_source_chunk(dict(row), cache) for row in rows]
        center = next((item for item in values if item and item["chunk_index"] == chunk_index), {})
        if not center:
            return {}
        center["neighbors"] = [item for item in values if item and item["chunk_index"] != chunk_index]
        return center

    def source_chunks_covering(self, source_id: str, spans: Iterable[Tuple[int, int, int]]) -> List[Dict[str, Any]]:
        """For each (page, start, end), the verified indexed child that overlaps it most, if any."""
        cache: Dict[Any, Any] = {}
        found = []
        for page_number, start, end in spans:
            row = self.conn.execute("""SELECT c.*,p.title,s.original_name,s.raw_path,s.sha256
                FROM source_chunks c JOIN sources s ON s.id=c.source_id LEFT JOIN papers p ON p.id=c.source_id
                WHERE c.source_id=? AND c.page_number=? AND c.char_start<? AND c.char_end>?
                AND s.deleted_at IS NULL AND COALESCE(p.status,'')<>'DELETED'
                ORDER BY MIN(c.char_end,?)-MAX(c.char_start,?) DESC,c.chunk_index LIMIT 1""",
                (source_id, int(page_number), int(end), int(start), int(end), int(start))).fetchone()
            item = self._validated_source_chunk(dict(row), cache) if row else {}
            if item:
                item["title"] = item.get("title") or item.get("original_name") or str(source_id)[:12]
                found.append(item)
        return found

    def read_source_sections(self, source_id, sections, max_chars):
        """Return bounded, located children spread across matching indexed headings."""
        names = [str(name).casefold() for name in sections if name][:12]
        if not names or max_chars <= 0:
            return []
        match = " OR ".join("instr(lower(c.section), ?) > 0" for _ in names)
        rows = self.conn.execute(
            """SELECT * FROM (SELECT c.*, p.title, s.sha256, s.raw_path, s.original_name,
               row_number() OVER (PARTITION BY c.section ORDER BY c.page_number,c.chunk_index) AS position
               FROM source_chunks c JOIN sources s ON c.source_id=s.id LEFT JOIN papers p ON p.id=s.id
               WHERE c.source_id=? AND s.deleted_at IS NULL AND COALESCE(p.status,'')<>'DELETED' AND ("""
            + match + ")) ORDER BY position,page_number,chunk_index LIMIT 64", [source_id, *names])
        result, cache = [], {}
        for row in rows:
            if len(row["content"]) > max_chars:
                continue
            verified = self._validated_source_chunk(dict(row), cache)
            if verified:
                result.append(verified)
                max_chars -= len(row["content"])
        return result

    def preview_source_chunks(self, source_id: str, limit: int, offset: int) -> Dict[str, Any]:
        """Page through the stored index, checking all returned slices against the same parsed original."""
        total = self.count_source_chunks(source_id)
        items, parents, cache = [], {}, {}
        if total:
            state = self.conn.execute("SELECT * FROM source_chunk_index_state WHERE source_id=?", (source_id,)).fetchone()
            if not state or state["source_hash"] != source_id or state["chunk_count"] != total:
                raise ValueError("原文索引身份已失效，请先重建索引。")
            rows = self.conn.execute("""SELECT c.*,s.raw_path,s.sha256 FROM source_chunks c
                JOIN sources s ON s.id=c.source_id WHERE c.source_id=? AND s.deleted_at IS NULL
                ORDER BY c.page_number,c.chunk_index LIMIT ? OFFSET ?""", (source_id, limit, offset))
            for row in rows:
                if (row["sha256"] != source_id or not row["parser_id"] or not row["parser_version"]
                        or any(row[key] != state[key] for key in ("parser_id", "parser_version", "chunker_version"))):
                    raise ValueError("分块索引版本已失效，请先重建索引。")
                item = self._validated_source_chunk(dict(row), cache)
                if not item:
                    raise ValueError("原文件、解析版本或片段位置未通过核对。")
                parent_key = item["parent_chunk_id"]
                if parent_key and parent_key not in parents:
                    parents[parent_key] = {"char_start": item["parent_char_start"], "char_end": item["parent_char_end"],
                                           "text": item["parent_content"]}
                items.append({key: item[key] for key in ("page_number", "chunk_index", "char_start", "char_end",
                    "content", "section", "splitter_tier", "parent_chunk_id", "parser_id", "parser_version", "locator")})
        return {"source_id": source_id, "total": total, "offset": offset, "limit": limit,
                "items": items, "parents": parents}

    def search_source_chunks(self, query: str, limit: int = 8, source_id: str = "") -> List[Dict[str, Any]]:
        """Retrieve immutable source excerpts independently of Wiki generation."""
        text, terms = _source_terms(query)
        if not text:
            return []
        limit = max(1, min(40, limit))
        conditions = ["COALESCE(p.status,'')<>'DELETED'", "s.deleted_at IS NULL"]
        params: List[Any] = []
        if source_id:
            conditions.append("c.source_id=?")
            params.append(source_id)
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(?:\+\+|#)|[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)+", text):
            # unicode61 indexes C++ as C and Bi-GCN as two words.
            conditions.append("instr(lower(c.content), ?) > 0")
            params.append(text.lower())
        where = " AND ".join(conditions)
        prefix = (
            "SELECT c.*,p.title,s.original_name,s.raw_path,s.sha256 "
            "FROM source_chunks c "
            "LEFT JOIN papers p ON p.id=c.source_id "
            "JOIN sources s ON s.id=c.source_id "
        )
        rows = []
        if self.source_fts_available:
            if terms:
                expression = " OR ".join(_fts_quote(t) for t in terms[:24])
                try:
                    rows = self.conn.execute(
                        prefix + "JOIN source_chunks_fts ON source_chunks_fts.rowid=c.id "
                        "WHERE source_chunks_fts MATCH ? AND " + where +
                        " ORDER BY bm25(source_chunks_fts),c.source_id,c.page_number,c.chunk_index LIMIT ?",
                        [expression, *params, min(limit * 4, 160)],
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = []
        # CJK queries can be substrings of tokens created by unicode61. A LIKE
        # fallback also works on SQLite builds without the FTS5 extension.
        if not rows:
            needles = list(dict.fromkeys([text.lower(), *terms[:24]]))
            hits = " + ".join("CASE WHEN instr(lower(c.content), ?) > 0 THEN 1 ELSE 0 END" for _ in needles)
            rows = self.conn.execute(
                "SELECT * FROM (" + prefix.replace("SELECT c.*", "SELECT (" + hits + ") AS term_hits,c.*")
                + "WHERE " + where + ") WHERE term_hits > 0 "
                "ORDER BY term_hits DESC,source_id,page_number,chunk_index LIMIT ?",
                [*needles, *params, min(limit * 4, 160)],
            ).fetchall()
        result: List[Dict[str, Any]] = []
        validated: Dict[str, Any] = {}
        for row in rows:
            item = self._validated_source_chunk(dict(row), validated)
            if not item:
                continue
            content = item["content"]
            source_key = str(item["source_id"])
            at = content.casefold().find(text.casefold())
            if at < 0:
                at = next((content.casefold().find(t.casefold()) for t in terms
                           if t and content.casefold().find(t.casefold()) >= 0), 0)
            begin = max(0, at - 120)
            end = min(len(content), begin + 600)
            # Avoid dangling English identifiers at excerpt boundaries, while
            # retaining exact source offsets and bounded context expansion.
            earliest = max(0, begin - 100)
            while begin > earliest and re.fullmatch(r"[A-Za-z0-9_]", content[begin - 1]) and re.fullmatch(r"[A-Za-z0-9_]", content[begin]):
                begin -= 1
            latest = min(len(content), end + 100)
            while end < latest and re.fullmatch(r"[A-Za-z0-9_]", content[end - 1]) and re.fullmatch(r"[A-Za-z0-9_]", content[end]):
                end += 1
            item["char_start"] = int(item["char_start"]) + begin
            item["char_end"] = int(row["char_start"]) + end
            item["excerpt"] = content[begin:end]
            item["content"] = item["excerpt"]
            item["evidence_text"] = item["excerpt"]
            item["source_hash_verified"] = True
            item["evidence_type"] = "original_text"
            item["evidence_key"] = f"raw:{source_key}:{item['page_number']}:{item['char_start']}:{item['char_end']}"
            item["title"] = item.get("title") or item.get("original_name") or source_key[:12]
            item["locator"] = f"page:{item['page_number']}#chars={item['char_start']}-{item['char_end']}"
            result.append(item)
            if len(result) >= limit:
                break
        return result

    def get_source(self, source_id: str) -> Optional[Dict[str, Any]]:
        row = self.conn.execute("SELECT * FROM sources WHERE id=? LIMIT 1", (source_id,)).fetchone()
        return dict(row) if row else None

    def mark_source_deleted(self, source_id: str) -> None:
        self.conn.execute(
            "UPDATE sources SET deleted_at=datetime('now'),updated_at=datetime('now') WHERE id=?",
            (source_id,),
        )
        self.conn.execute(
            "UPDATE papers SET status='DELETED',updated_at=datetime('now') WHERE id=?",
            (source_id,),
        )
        self.conn.execute(
            "UPDATE reviews SET status='RESOLVED',resolved_at=datetime('now'),updated_at=datetime('now') WHERE source_id=? AND status='OPEN'",
            (source_id,),
        )
        self.conn.commit()

    @staticmethod
    def _job_dict(row: sqlite3.Row) -> Dict[str, Any]:
        result = dict(row)
        for name in ("progress", "stage_timings"):
            try:
                value = json.loads(result.get(name) or "{}")
                result[name] = value if isinstance(value, dict) else {}
            except (ValueError, TypeError):
                result[name] = {}
        result["force_refresh"] = bool(result.get("force_refresh"))
        return result

    def enqueue_ingest_job(
        self,
        source_id: str,
        source_path: str,
        quality_mode: str = "basic",
        max_attempts: int = 3,
        force_refresh: bool = False,
        operation: str = "ingest",
        focus: str = "",
    ) -> Dict[str, Any]:
        mode = quality_mode if quality_mode in {"basic", "standard", "high"} else "basic"
        if operation not in {"ingest", "enrich", "supplement"}:
            raise ValueError("operation must be ingest, enrich or supplement")
        from ..extraction.paper_fusion import valid_focus
        if focus and not valid_focus(focus):
            raise ValueError("Invalid supplement focus")
        if operation == "supplement" and not focus:
            raise ValueError("supplement operation requires focus")
        active = self.conn.execute(
            """SELECT * FROM ingest_jobs
               WHERE source_id=? AND status IN ('PENDING','RUNNING','PAUSED')
               ORDER BY id DESC LIMIT 1""",
            (source_id,),
        ).fetchone()
        if active:
            existing = self._job_dict(active)
            if (existing["quality_mode"], existing.get("operation") or "ingest", existing.get("focus") or "", existing["force_refresh"]) != (mode, operation, focus, bool(force_refresh)):
                raise IngestJobConflict("This source already has a different active task; finish or cancel it before choosing another operation")
            return self._job_dict(active)
        cursor = self.conn.execute(
            """INSERT INTO ingest_jobs(
                   source_id,source_path,status,stage,quality_mode,attempts,max_attempts,
                   error_message,created_at,updated_at,force_refresh,operation,focus
               ) VALUES(?,?,'PENDING','QUEUED',?,0,?,'',datetime('now'),datetime('now'),?,?,?)""",
            (source_id, source_path, mode, max(1, min(10, int(max_attempts))), int(force_refresh), operation, focus),
        )
        self.conn.commit()
        row = self.conn.execute("SELECT * FROM ingest_jobs WHERE id=?", (cursor.lastrowid,)).fetchone()
        return self._job_dict(row)

    def claim_next_ingest_job(self, job_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        try:
            self.conn.execute("BEGIN IMMEDIATE")
            if job_id is None:
                row = self.conn.execute(
                    """SELECT * FROM ingest_jobs
                       WHERE status='PENDING' AND attempts < max_attempts
                       ORDER BY created_at,id LIMIT 1"""
                ).fetchone()
            else:
                row = self.conn.execute(
                    """SELECT * FROM ingest_jobs
                       WHERE id=? AND status='PENDING' AND attempts < max_attempts LIMIT 1""",
                    (job_id,),
                ).fetchone()
            if not row:
                self.conn.commit()
                return None
            self.conn.execute(
                """UPDATE ingest_jobs SET status='RUNNING',stage='STARTING',attempts=attempts+1,
                   started_at=datetime('now'),finished_at=NULL,error_message='',progress='{}',stage_timings='{}',updated_at=datetime('now')
                   WHERE id=?""",
                (int(row["id"]),),
            )
            self.conn.commit()
            claimed = self.conn.execute("SELECT * FROM ingest_jobs WHERE id=?", (int(row["id"]),)).fetchone()
            return self._job_dict(claimed) if claimed else None
        except Exception:
            self.conn.rollback()
            raise

    def update_ingest_job(
        self,
        job_id: int,
        status: Optional[str] = None,
        stage: Optional[str] = None,
        error_message: Optional[str] = None,
        progress: Optional[Dict[str, Any]] = None,
        stage_timings: Optional[Dict[str, Any]] = None,
    ) -> None:
        fields = ["updated_at=datetime('now')"]
        params: List[Any] = []
        if status is not None:
            fields.append("status=?")
            params.append(status)
            if status in {"SUCCEEDED", "FAILED", "CANCELLED"}:
                fields.append("finished_at=datetime('now')")
        if stage is not None:
            fields.append("stage=?")
            params.append(stage)
        if error_message is not None:
            fields.append("error_message=?")
            params.append(error_message[:2000])
        if progress is not None:
            fields.append("progress=?")
            params.append(json.dumps(progress, ensure_ascii=False))
        if stage_timings is not None:
            fields.append("stage_timings=?")
            params.append(json.dumps(stage_timings, ensure_ascii=False))
        params.append(job_id)
        self.conn.execute("UPDATE ingest_jobs SET " + ",".join(fields) + " WHERE id=?", params)
        self.conn.commit()

    def get_ingest_job(self, job_id: int) -> Optional[Dict[str, Any]]:
        row = self.conn.execute("SELECT * FROM ingest_jobs WHERE id=? LIMIT 1", (job_id,)).fetchone()
        return self._job_dict(row) if row else None

    def latest_ingest_job(self, source_id: str) -> Optional[Dict[str, Any]]:
        row = self.conn.execute(
            "SELECT * FROM ingest_jobs WHERE source_id=? ORDER BY id DESC LIMIT 1",
            (source_id,),
        ).fetchone()
        return self._job_dict(row) if row else None

    def list_ingest_jobs(self, status: str = "", limit: int = 200) -> List[Dict[str, Any]]:
        if status:
            rows = self.conn.execute(
                "SELECT * FROM ingest_jobs WHERE status=? ORDER BY id DESC LIMIT ?",
                (status.upper(), limit),
            ).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM ingest_jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self._job_dict(row) for row in rows]

    def retry_ingest_job(self, job_id: int, quality_mode: Optional[str] = None, force_refresh: bool = False) -> Optional[Dict[str, Any]]:
        row = self.conn.execute("SELECT * FROM ingest_jobs WHERE id=?", (job_id,)).fetchone()
        if not row or str(row["status"]) not in {"FAILED", "CANCELLED", "PAUSED"}:
            return None
        active = self.conn.execute(
            "SELECT id FROM ingest_jobs WHERE source_id=? AND id<>? AND status IN ('PENDING','RUNNING','PAUSED') LIMIT 1",
            (row["source_id"], job_id),
        ).fetchone()
        if active:
            raise IngestJobConflict("This source already has an active task; it cannot be retried concurrently")
        attempts = int(row["attempts"] or 0)
        max_attempts = int(row["max_attempts"] or 3)
        if attempts >= max_attempts:
            self.conn.execute("UPDATE ingest_jobs SET attempts=0 WHERE id=?", (job_id,))
        mode = quality_mode if quality_mode in {"basic", "standard", "high"} else str(row["quality_mode"] or "basic")
        self.conn.execute(
            """UPDATE ingest_jobs SET status='PENDING',stage='QUEUED',error_message='',
               quality_mode=?,force_refresh=?,started_at=NULL,finished_at=NULL,updated_at=datetime('now') WHERE id=?""",
            (mode, int(force_refresh), job_id),
        )
        self.conn.commit()
        return self.get_ingest_job(job_id)

    def cancel_ingest_job(self, job_id: int) -> bool:
        cursor = self.conn.execute(
            """UPDATE ingest_jobs SET status='CANCELLED',stage='CANCELLED',
               finished_at=datetime('now'),updated_at=datetime('now')
               WHERE id=? AND status IN ('PENDING','PAUSED')""",
            (job_id,),
        )
        self.conn.commit()
        return bool(cursor.rowcount)

    def fail_interrupted_jobs(self) -> int:
        cursor = self.conn.execute(
            """UPDATE ingest_jobs SET status='FAILED',stage='INTERRUPTED',
               error_message='PROCESS_INTERRUPTED: the previous Web process stopped before this job completed.',
               finished_at=datetime('now'),updated_at=datetime('now')
               WHERE status='RUNNING'"""
        )
        self.conn.commit()
        return int(cursor.rowcount)

    def add_review(
        self,
        kind: str,
        message: str,
        source_id: Optional[str] = None,
        severity: str = "warning",
        page_id: Optional[int] = None,
        page_path: str = "",
        details: Optional[Dict[str, Any]] = None,
    ) -> int:
        existing = self.conn.execute(
            """SELECT id FROM reviews WHERE kind=? AND message=?
               AND COALESCE(source_id,'')=COALESCE(?,'') AND COALESCE(page_path,'')=COALESCE(?,'')
               LIMIT 1""",
            (kind, message, source_id, page_path),
        ).fetchone()
        if existing:
            return int(existing["id"])
        cursor = self.conn.execute(
            """INSERT INTO reviews(
                   source_id,page_id,page_path,kind,severity,message,details,status,created_at,updated_at
               ) VALUES(?,?,?,?,?,?,?,'OPEN',datetime('now'),datetime('now'))""",
            (
                source_id,
                page_id,
                page_path,
                kind,
                severity,
                message,
                json.dumps(details or {}, ensure_ascii=False),
            ),
        )
        self.conn.commit()
        return int(cursor.lastrowid)

    def list_reviews(self, status: str = "OPEN", limit: int = 200) -> List[Dict[str, Any]]:
        if status:
            rows = self.conn.execute(
                "SELECT * FROM reviews WHERE status=? ORDER BY created_at DESC,id DESC LIMIT ?",
                (status.upper(), limit),
            ).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM reviews ORDER BY created_at DESC,id DESC LIMIT ?", (limit,)).fetchall()
        values: List[Dict[str, Any]] = []
        for row in rows:
            value = dict(row)
            try:
                value["details"] = json.loads(str(value.get("details") or "{}"))
            except (TypeError, ValueError, json.JSONDecodeError):
                value["details"] = {}
            values.append(value)
        return values

    def resolve_review(self, review_id: int) -> bool:
        cursor = self.conn.execute(
            """UPDATE reviews SET status='RESOLVED',resolved_at=datetime('now'),updated_at=datetime('now')
               WHERE id=? AND status='OPEN'""",
            (review_id,),
        )
        self.conn.commit()
        return bool(cursor.rowcount)

    def find_duplicate(self, file_hash: str, title: str) -> Optional[sqlite3.Row]:
        row = self.conn.execute("SELECT * FROM papers WHERE id=? OR lower(title)=lower(?) LIMIT 1", (file_hash, title)).fetchone()
        return row

    def find_indexed_title_duplicate(self, title: str, exclude_id: str) -> Optional[sqlite3.Row]:
        return self.conn.execute(
            """SELECT * FROM papers
               WHERE id<>? AND status='INDEXED' AND lower(trim(title))=lower(trim(?))
               LIMIT 1""",
            (exclude_id, title),
        ).fetchone()

    def find_by_hash(self, file_hash: str) -> Optional[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM papers WHERE id=? LIMIT 1", (file_hash,)).fetchone()

    def get_paper(self, paper_id: str) -> Optional[Dict[str, Any]]:
        row = self.conn.execute("SELECT * FROM papers WHERE id=? LIMIT 1", (paper_id,)).fetchone()
        return self._paper_dict(row) if row else None

    def fail_interrupted(self) -> int:
        statuses = ("UPLOADED", "EXTRACTING", "EXTRACTED", "WIKI_CREATED")
        cursor = self.conn.execute(
            """UPDATE papers
               SET status='FAILED',
                   error_message='PROCESS_INTERRUPTED: the previous Web process stopped before ingestion completed; retry this document.',
                   updated_at=datetime('now')
               WHERE status IN (?,?,?,?) AND NOT EXISTS (
                 SELECT 1 FROM ingest_jobs j WHERE j.source_id=papers.id AND j.status='PENDING'
               )""",
            statuses,
        )
        self.conn.commit()
        return int(cursor.rowcount)

    def list_papers(
        self,
        query: str = "",
        status: str = "",
        page: int = 1,
        page_size: int = 20,
        file_type: str = "",
        year: Optional[int] = None, reading_state: str = "", favorite: bool = False,
        tag: str = "", topic: str = "",
    ) -> Dict[str, Any]:
        clauses: List[str] = []
        params: List[Any] = []
        if query.strip():
            like = "%" + query.strip() + "%"
            clauses.append("(title LIKE ? OR authors LIKE ? OR source_path LIKE ?)")
            params.extend([like, like, like])
        if status.strip():
            clauses.append("status = ?")
            params.append(status.strip().upper())
        else:
            clauses.append("status <> 'DELETED'")
        if file_type.strip():
            suffix = file_type.strip().lower().lstrip(".")
            suffixes = ("md", "markdown") if suffix in {"md", "markdown"} else (suffix,)
            clauses.append("(" + " OR ".join("lower(COALESCE(NULLIF(raw_path,''),source_path)) LIKE ?" for _ in suffixes) + ")")
            params.extend("%." + value for value in suffixes)
        if year:
            clauses.append("papers.year=?")
            params.append(year)
        if reading_state:
            clauses.append("COALESCE(r.reading_state,'unread')=?")
            params.append(reading_state)
        if favorite:
            clauses.append("r.favorite=1")
        for label, topic_only in ((tag.strip(), False), (topic.strip(), True)):
            if not label:
                continue
            entity_type = "w.type='topic'" if topic_only else "w.type IN ('topic','dataset','method')"
            entity = ("EXISTS (SELECT 1 FROM page_sources ps JOIN wiki_pages w ON w.id=ps.page_id "
                      "WHERE ps.source_id=papers.id AND " + entity_type + " AND w.title=? COLLATE NOCASE)")
            params.append(label)
            if not topic_only:
                entity = "(" + entity + " OR EXISTS (SELECT 1 FROM paper_tags t WHERE t.source_id=papers.id AND t.tag=?))"
                params.append(label)
            clauses.append(entity)
        source = " FROM papers"
        if reading_state or favorite:
            source += " LEFT JOIN paper_reading r ON papers.id=r.source_id"
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        total = int(self.conn.execute("SELECT count(*)" + source + where, params).fetchone()[0])
        offset = max(0, page - 1) * page_size
        rows = self.conn.execute(
            "SELECT papers.*" + source + where + " ORDER BY updated_at DESC, created_at DESC, id LIMIT ? OFFSET ?",
            [*params, page_size, offset],
        ).fetchall()
        return {"items": [self._paper_dict(row) for row in rows], "total": total, "page": page, "page_size": page_size}

    def overview(self) -> Dict[str, Any]:
        statuses = {
            str(row["status"]): int(row["count"])
            for row in self.conn.execute("SELECT status, count(*) AS count FROM papers GROUP BY status")
        }
        page_types = {
            str(row["type"]): int(row["count"])
            for row in self.conn.execute("SELECT type, count(*) AS count FROM wiki_pages GROUP BY type")
        }
        return {
            "documents": sum(count for status, count in statuses.items() if status != "DELETED"),
            "library_id": self.library_id,
            "statuses": statuses,
            "wiki_pages": int(self.conn.execute("SELECT count(*) FROM wiki_pages").fetchone()[0]),
            "links": int(self.conn.execute("SELECT count(*) FROM links").fetchone()[0]),
            "sources": int(self.conn.execute("SELECT count(*) FROM sources WHERE deleted_at IS NULL").fetchone()[0]),
            "open_reviews": int(self.conn.execute("SELECT count(*) FROM reviews WHERE status='OPEN'").fetchone()[0]),
            "queue": {
                str(row["status"]): int(row["count"])
                for row in self.conn.execute("SELECT status,count(*) AS count FROM ingest_jobs GROUP BY status")
            },
            "page_types": page_types,
        }

    def list_wiki_pages(self, query: str = "", page_type: str = "", limit: int = 100, stable_id: str = "") -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if query.strip():
            clauses.append("""(wiki_pages.title LIKE ? OR normalize_name(wiki_pages.title) LIKE ?
                           OR EXISTS (SELECT 1 FROM aliases a WHERE a.entity_id=wiki_pages.id
                                      AND (a.alias LIKE ? OR normalize_name(a.alias) LIKE ?)))""")
            raw_query = "%" + query.strip() + "%"
            normalized_query = "%" + (normalize_name(query) or query.strip()) + "%"
            params.extend((raw_query, normalized_query, raw_query, normalized_query))
        if page_type.strip():
            clauses.append("type = ?")
            params.append(page_type.strip())
        if stable_id:
            clauses.append("stable_id = ?")
            params.append(stable_id)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self.conn.execute(
            "SELECT id,stable_id,title,type,path,created_at,updated_at FROM wiki_pages" + where + " ORDER BY type,title LIMIT ?",
            [*params, limit],
        ).fetchall()
        return [dict(row) for row in rows]

    def count_wiki_pages(self, query: str = "", page_type: str = "") -> int:
        clauses: List[str] = []
        params: List[Any] = []
        if query.strip():
            clauses.append("""(wiki_pages.title LIKE ? OR normalize_name(wiki_pages.title) LIKE ?
                           OR EXISTS (SELECT 1 FROM aliases a WHERE a.entity_id=wiki_pages.id
                                      AND (a.alias LIKE ? OR normalize_name(a.alias) LIKE ?)))""")
            raw_query = "%" + query.strip() + "%"
            normalized_query = "%" + (normalize_name(query) or query.strip()) + "%"
            params.extend((raw_query, normalized_query, raw_query, normalized_query))
        if page_type.strip():
            clauses.append("type = ?")
            params.append(page_type.strip())
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        return int(self.conn.execute("SELECT count(*) FROM wiki_pages" + where, params).fetchone()[0])

    def get_wiki_page(self, page_id: int) -> Optional[Dict[str, Any]]:
        row = self.conn.execute(
            """SELECT wp.id,wp.stable_id,wp.title,wp.type,wp.path,wp.created_at,wp.updated_at,c.content
               FROM wiki_pages wp LEFT JOIN chunks c ON c.page_id=wp.id WHERE wp.id=? LIMIT 1""",
            (page_id,),
        ).fetchone()
        if not row:
            return None
        value = dict(row)
        value["sources"] = self.get_page_sources(page_id)
        return value

    def get_page_sources(self, page_id: int) -> List[Dict[str, Any]]:
        verified = [dict(row) for row in self.conn.execute(
            """SELECT pe.*, 'compiled claim evidence' AS section,s.original_name,s.raw_path,s.sha256
               FROM page_evidence pe JOIN sources s ON s.id=pe.source_id
               WHERE pe.page_id=? AND pe.verification_status='supported'
               AND s.deleted_at IS NULL
               ORDER BY pe.source_id,pe.page_number,pe.char_start,pe.claim_id""", (page_id,))]
        verified_ids = {value["source_id"] for value in verified}
        rows = self.conn.execute(
            """SELECT ps.source_id,ps.source_path,ps.locator,ps.page_number,
                      ps.section,ps.evidence_text,ps.char_start,ps.char_end,ps.paragraph,ps.confidence,
                      ps.parser_id,ps.parser_version,
                      s.original_name,s.raw_path,s.sha256
               FROM page_sources ps LEFT JOIN sources s ON s.id=ps.source_id
               WHERE ps.page_id=? AND s.deleted_at IS NULL ORDER BY s.original_name,ps.source_id""",
            (page_id,),
        ).fetchall()
        return verified + [dict(row) for row in rows if row["source_id"] not in verified_ids]

    def enrich_source_evidence(self, source_id: str, pages: Iterable[Any], parser_id: str = "", parser_version: str = "") -> int:
        """Attach a reproducible page/character locator to every derived Wiki page.

        The locator points into the immutable parsed source, not into generated Wiki
        prose. Exact page-title matches are preferred. When a derived title is not
        present verbatim (for example, an LLM-normalized topic), the first non-empty
        source page is retained as a clearly labelled fallback excerpt.
        """
        source_pages = [
            (int(getattr(page, "number", 0) or 0), str(getattr(page, "text", "") or ""))
            for page in pages
            if str(getattr(page, "text", "") or "").strip()
        ]
        if not source_pages:
            return 0
        rows = self.conn.execute(
            """SELECT wp.id,wp.title,wp.type,c.content
               FROM page_sources ps JOIN wiki_pages wp ON wp.id=ps.page_id
               LEFT JOIN chunks c ON c.page_id=wp.id
               WHERE ps.source_id=? ORDER BY wp.type,wp.title""",
            (source_id,),
        ).fetchall()
        updated = 0
        for row in rows:
            title = str(row["title"] or "").strip()
            match_page = source_pages[0]
            match_start = -1
            for page_number, text in source_pages:
                start = text.casefold().find(title.casefold()) if title else -1
                if start >= 0:
                    match_page = (page_number, text)
                    match_start = start
                    break
            page_number, text = match_page
            if match_start < 0:
                # Try a distinctive generated statement before falling back to page 1.
                content = re.sub(r"^---.*?---", "", str(row["content"] or ""), flags=re.S)
                candidates = [
                    value.strip()
                    for value in re.split(r"\n+", content)
                    if len(value.strip()) >= 24 and not value.lstrip().startswith(("#", "- [["))
                ]
                for candidate in candidates[:8]:
                    needle = candidate[:80]
                    for candidate_page, candidate_text in source_pages:
                        start = candidate_text.casefold().find(needle.casefold())
                        if start >= 0:
                            page_number, text, match_start = candidate_page, candidate_text, start
                            break
                    if match_start >= 0:
                        break
            exact = match_start >= 0
            if match_start < 0:
                match_start = 0
            paragraph_start = max(0, text.rfind("\n", 0, match_start) + 1)
            paragraph_end = text.find("\n\n", match_start)
            if paragraph_end < 0 or paragraph_end - paragraph_start > 900:
                paragraph_end = min(len(text), max(match_start + max(len(title), 1), paragraph_start + 650))
            char_end = min(len(text), paragraph_end, paragraph_start + 700)
            evidence = text[paragraph_start:char_end]
            locator = f"page:{page_number}#chars={paragraph_start}-{char_end}"
            section = title if exact else "source excerpt (fallback)"
            self.conn.execute(
                """UPDATE page_sources SET locator=?,page_number=?,section=?,evidence_text=?,
                     char_start=?,char_end=?,paragraph=?,confidence=?,parser_id=?,parser_version=? WHERE page_id=? AND source_id=?""",
                (locator, page_number, section, evidence, paragraph_start, char_end,
                 len(re.findall(r"\n\s*\n", text[:paragraph_start])) + 1,
                 "keyword_hit" if exact else "source_excerpt_fallback", parser_id, parser_version, int(row["id"]), source_id),
            )
            updated += 1
        self.conn.commit()
        return updated

    def list_pages_for_source(self, source_id: str) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            """SELECT wp.id,wp.stable_id,wp.title,wp.type,wp.path,wp.created_at,wp.updated_at
               FROM page_sources ps JOIN wiki_pages wp ON wp.id=ps.page_id
               WHERE ps.source_id=? ORDER BY wp.type,wp.title""",
            (source_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def upsert_embedding(
        self,
        page_id: int,
        model: str,
        vector: Sequence[float],
        content_hash: str,
    ) -> None:
        self.conn.execute(
            """INSERT INTO embeddings(page_id,model,dimensions,vector,content_hash,updated_at)
               VALUES(?,?,?,?,?,datetime('now'))
               ON CONFLICT(page_id) DO UPDATE SET model=excluded.model,
                 dimensions=excluded.dimensions,vector=excluded.vector,
                 content_hash=excluded.content_hash,updated_at=datetime('now')""",
            (page_id, model, len(vector), json.dumps(list(vector)), content_hash),
        )
        self.conn.commit()

    def get_embedding_record(self, page_id: int) -> Optional[Dict[str, Any]]:
        row = self.conn.execute("SELECT * FROM embeddings WHERE page_id=?", (page_id,)).fetchone()
        return dict(row) if row else None

    def list_embeddings(self, model: str = "", source_id: str = "") -> List[Dict[str, Any]]:
        sql = ("SELECT e.*,wp.title,wp.type,wp.path,c.content FROM embeddings e "
               "JOIN wiki_pages wp ON wp.id=e.page_id LEFT JOIN chunks c ON c.page_id=e.page_id")
        filters, params = [], []
        if model:
            filters.append("e.model=?")
            params.append(model)
        if source_id:
            filters.append("e.page_id IN (SELECT page_id FROM page_sources WHERE source_id=?)")
            params.append(source_id)
        if filters:
            sql += " WHERE " + " AND ".join(filters)
        return [dict(row) for row in self.conn.execute(sql, params)]

    def related_pages(self, page_id: int, limit: int = 12, source_id: str = "") -> List[Dict[str, Any]]:
        page = self.conn.execute("SELECT id,title,type,path FROM wiki_pages WHERE id=?", (page_id,)).fetchone()
        if not page:
            return []
        scope_sql = " WHERE id IN (SELECT page_id FROM page_sources WHERE source_id=?)" if source_id else ""
        pages = {int(row["id"]): dict(row) for row in self.conn.execute(
            "SELECT id,title,type,path FROM wiki_pages" + scope_sql, (source_id,) if source_id else ())}
        adjacency: Dict[int, set] = {value: set() for value in pages}
        for row in self.conn.execute("SELECT source_id,target_id FROM links"):
            source_id, target_id = int(row["source_id"]), int(row["target_id"])
            adjacency.setdefault(source_id, set()).add(target_id)
            adjacency.setdefault(target_id, set()).add(source_id)
        own_sources = {
            str(row["source_id"])
            for row in self.conn.execute("SELECT source_id FROM page_sources WHERE page_id=?", (page_id,))
        }
        scores: Dict[int, float] = {}
        reasons: Dict[int, List[str]] = {}
        for candidate_id, candidate in pages.items():
            if candidate_id == page_id:
                continue
            score = 0.0
            candidate_reasons: List[str] = []
            if candidate_id in adjacency.get(page_id, set()):
                score += 3.0
                candidate_reasons.append("direct_link")
            candidate_sources = {
                str(row["source_id"])
                for row in self.conn.execute("SELECT source_id FROM page_sources WHERE page_id=?", (candidate_id,))
            }
            overlap = len(own_sources & candidate_sources)
            if overlap:
                score += 4.0 * overlap
                candidate_reasons.append("shared_source")
            common = adjacency.get(page_id, set()) & adjacency.get(candidate_id, set())
            if common:
                score += 1.5 * len(common)
                candidate_reasons.append("common_neighbor")
            if str(candidate["type"]) == str(page["type"]):
                score += 0.5
                candidate_reasons.append("same_type")
            if score > 0:
                scores[candidate_id] = score
                reasons[candidate_id] = candidate_reasons
        ranked = sorted(scores, key=lambda value: (-scores[value], str(pages[value]["title"]).casefold()))[:limit]
        return [{**pages[value], "score": scores[value], "reasons": reasons[value]} for value in ranked]

    def replace_graph(self, nodes: Sequence[Dict[str, Any]], edges: Sequence[Dict[str, Any]], digest: str) -> Dict[str, Any]:
        try:
            self.conn.execute("BEGIN IMMEDIATE")
            self.conn.execute("DELETE FROM graph_edges")
            self.conn.execute("DELETE FROM graph_nodes")
            for node in nodes:
                self.conn.execute(
                    """INSERT INTO graph_nodes(
                         id,name,type,page_id,source_id,path,source_doc,page_number,
                         char_start,char_end,confidence,created_at
                       ) VALUES(?,?,?,?,?,?,?,?,?,?,?,datetime('now'))""",
                    (
                        node["id"], node["name"], node["type"], node.get("page_id"),
                        node.get("source_id"), node.get("path", ""), node.get("source_doc", ""),
                        int(node.get("page_number") or 0), int(node.get("char_start") or 0),
                        int(node.get("char_end") or 0), node.get("confidence", "metadata_exact"),
                    ),
                )
            node_ids = {str(node["id"]) for node in nodes}
            for edge in edges:
                if str(edge["source"]) not in node_ids or str(edge["target"]) not in node_ids:
                    raise ValueError("graph edge references a missing endpoint: " + str(edge["id"]))
                if str(edge["source"]) == str(edge["target"]):
                    raise ValueError("graph self-loop is not allowed: " + str(edge["id"]))
                self.conn.execute(
                    """INSERT INTO graph_edges(
                         id,source,target,relation,semantic,doc_id,page_number,evidence,locator,char_start,char_end,confidence,created_at
                       ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,datetime('now'))""",
                    (
                        edge["id"], edge["source"], edge["target"], edge["relation"],
                        edge["semantic"], edge.get("doc_id", ""), int(edge.get("page_number") or 0),
                        edge.get("evidence", ""),
                        edge.get("locator", ""), int(edge.get("char_start") or 0),
                        int(edge.get("char_end") or 0), edge.get("confidence", "metadata_exact"),
                    ),
                )
            self.conn.execute(
                "INSERT INTO graph_runs(generated_at,node_count,edge_count,digest) VALUES(datetime('now'),?,?,?)",
                (len(nodes), len(edges), digest),
            )
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        return self.graph_overview()

    def list_graph_nodes(self, node_type: str = "", query: str = "", limit: int = 2000) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if node_type.strip():
            clauses.append("type=?")
            params.append(node_type.strip().upper())
        if query.strip():
            clauses.append("name LIKE ?")
            params.append("%" + query.strip() + "%")
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        rows = self.conn.execute(
            "SELECT * FROM graph_nodes" + where + " ORDER BY type,name LIMIT ?",
            [*params, limit],
        ).fetchall()
        return [dict(row) for row in rows]

    def list_graph_edges(self, semantic: str = "", limit: int = 10000) -> List[Dict[str, Any]]:
        if semantic.strip():
            rows = self.conn.execute(
                "SELECT * FROM graph_edges WHERE semantic=? ORDER BY source,target LIMIT ?",
                (semantic.strip().upper(), limit),
            ).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM graph_edges ORDER BY semantic,source,target LIMIT ?", (limit,)).fetchall()
        return [dict(row) for row in rows]

    def graph_overview(self) -> Dict[str, Any]:
        run = self.conn.execute("SELECT * FROM graph_runs ORDER BY id DESC LIMIT 1").fetchone()
        node_types = {
            str(row["type"]): int(row["count"])
            for row in self.conn.execute("SELECT type,count(*) AS count FROM graph_nodes GROUP BY type")
        }
        edge_semantics = {
            str(row["semantic"]): int(row["count"])
            for row in self.conn.execute("SELECT semantic,count(*) AS count FROM graph_edges GROUP BY semantic")
        }
        return {
            "mode": "deterministic-local-contract",
            "generated_at": run["generated_at"] if run else None,
            "digest": run["digest"] if run else None,
            "stats": {"nodes": sum(node_types.values()), "edges": sum(edge_semantics.values())},
            "node_types": node_types,
            "edge_semantics": edge_semantics,
        }

    def graph(self, limit: int = 500) -> Dict[str, Any]:
        overview = self.graph_overview()
        nodes = self.list_graph_nodes(limit=limit)
        node_ids = {str(node["id"]) for node in nodes}
        edges = [
            edge for edge in self.list_graph_edges(limit=max(limit * 8, 2000))
            if str(edge["source"]) in node_ids and str(edge["target"]) in node_ids
        ]
        return {**overview, "nodes": nodes, "edges": edges, "truncated": overview["stats"]["nodes"] > len(nodes)}

    @staticmethod
    def _paper_dict(row: sqlite3.Row) -> Dict[str, Any]:
        value = dict(row)
        try:
            value["authors"] = json.loads(str(value.get("authors") or "[]"))
        except (TypeError, ValueError, json.JSONDecodeError):
            value["authors"] = []
        return value

    def _clear_ambiguous_page_ids(self) -> None:
        self.conn.execute("""UPDATE wiki_pages SET stable_id=NULL WHERE stable_id IN (
            SELECT stable_id FROM wiki_pages WHERE stable_id IS NOT NULL GROUP BY stable_id HAVING count(*) > 1
        )""")

    def rebuild(self, wiki: WikiManager, excluded_paths: Optional[Sequence[Path]] = None) -> Dict[str, int]:
        pages = list(wiki.all_pages())
        extra_excluded = {Path(value).resolve() for value in (excluded_paths or [])}
        pages = [path for path in pages if path.resolve() not in extra_excluded]
        manifest_path = wiki.root / "manifest.json"
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if "excluded_wiki_paths" in manifest:
                excluded = {(wiki.root / str(value)).resolve() for value in manifest["excluded_wiki_paths"]}
            else:
                workspace = wiki.root.parent.resolve()
                excluded = {(workspace / str(value)).resolve() for value in manifest.get("excluded_paths", [])}
            pages = [path for path in pages if path.resolve() not in excluded]
        existing = {row["path"]: row for row in self.conn.execute("SELECT * FROM wiki_pages")}
        source_rows = [dict(row) for row in self.conn.execute(
            """SELECT p.id,p.title,p.source_path,p.raw_path
               FROM papers p LEFT JOIN sources s ON s.id=p.id
               WHERE p.status<>'DELETED' AND COALESCE(s.deleted_at,'')=''"""
        )]
        paper_titles: Dict[str, set] = {}
        for row in source_rows:
            paper_titles.setdefault(str(row["title"]).casefold(), set()).add(str(row["id"]))
        source_by_title = {title: next(iter(ids)) for title, ids in paper_titles.items() if len(ids) == 1}
        source_by_path: Dict[str, str] = {}
        source_paths: Dict[str, str] = {}
        for row in source_rows:
            source_id = str(row["id"])
            source_paths[source_id] = str(row.get("raw_path") or row.get("source_path") or "")
            for value in (row.get("raw_path"), row.get("source_path")):
                if value:
                    source_by_path[str(value)] = source_id
                    source_by_path[Path(str(value)).as_posix()] = source_id
        page_ids: Dict[str, int] = {}
        title_targets: Dict[str, set] = {}
        alias_targets: Dict[str, set] = {}
        # Aliases describe the current page set only. Rebuilding them removes
        # renamed/removed aliases and orphan rows without invalidating chunks.
        self.conn.execute("DELETE FROM aliases")
        changed_count = 0
        for path in pages:
            content = path.read_text(encoding="utf-8")
            content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
            front = parse_frontmatter(content)
            page_type = str(front.get("type") or path.parent.name.rstrip("s"))
            stable_id = _stable_page_id(front, page_type)
            title = str(front.get("title") or front.get("name") or path.stem.replace("-", " "))
            old = existing.get(str(path))
            if old:
                page_id = int(old["id"])
                self.conn.execute("UPDATE wiki_pages SET title=?,type=?,stable_id=?,updated_at=datetime('now') WHERE id=?",
                                  (title, page_type, stable_id, page_id))
            else:
                cursor = self.conn.execute("INSERT INTO wiki_pages(title,type,path,stable_id,created_at,updated_at) "
                                           "VALUES(?,?,?,?,datetime('now'),datetime('now'))", (title, page_type, str(path), stable_id))
                page_id = int(cursor.lastrowid)
            page_ids[str(path)] = page_id
            title_key = normalize_name(title)
            if title_key:
                title_targets.setdefault(title_key, set()).add(page_id)
            declared_aliases = front.get("aliases") or []
            if isinstance(declared_aliases, str):
                declared_aliases = [declared_aliases]
            elif not isinstance(declared_aliases, list):
                declared_aliases = []
            display_title = front.get("display_title")
            values = [value.strip() for value in declared_aliases if isinstance(value, str) and value.strip()]
            if isinstance(display_title, str) and display_title.strip():
                values.append(display_title.strip())
            for alias in dict.fromkeys(values):
                alias_key = normalize_name(alias)
                if not alias_key:
                    continue
                self.conn.execute("INSERT OR IGNORE INTO aliases(entity_id,alias) VALUES(?,?)", (page_id, alias))
                alias_targets.setdefault(alias_key, set()).add(page_id)
            changed = not old or old["content_hash"] != content_hash
            if changed:
                changed_count += 1
                self.conn.execute("DELETE FROM chunks WHERE page_id=?", (page_id,))
                self.conn.execute("INSERT INTO chunks(page_id,content,source) VALUES(?,?,?)", (page_id, content, str(path)))
                self.conn.execute("DELETE FROM embeddings WHERE page_id=?", (page_id,))
                self.conn.execute("UPDATE wiki_pages SET content_hash=? WHERE id=?", (content_hash, page_id))
            self.conn.execute("DELETE FROM page_evidence WHERE page_id=?", (page_id,))
            self.conn.execute("DELETE FROM page_sources WHERE page_id=?", (page_id,))
            declared = front.get("sources") or front.get("source_hash") or []
            if isinstance(declared, str):
                declared_sources = [declared]
            elif isinstance(declared, list):
                declared_sources = [str(value) for value in declared]
            else:
                declared_sources = []
            source_value = str(front.get("source") or "")
            if source_value:
                matched = source_by_path.get(source_value) or source_by_path.get(Path(source_value).as_posix())
                if not matched:
                    prefix = Path(source_value).name.split("-", 1)[0]
                    prefix_matches = [source_id for source_id in source_paths if len(prefix) >= 8 and source_id.startswith(prefix)]
                    if len(prefix_matches) == 1:
                        matched = prefix_matches[0]
                if matched:
                    declared_sources.append(matched)
            title_source = source_by_title.get(title.casefold())
            if page_type == "paper" and not declared_sources and title_source:
                declared_sources.append(title_source)
            for linked_title in wiki_links(content):
                if re.fullmatch(r"paper:[0-9a-f]{64}", linked_title):
                    linked_source = linked_title[6:] if linked_title[6:] in source_paths else None
                else:
                    linked_source = source_by_title.get(linked_title.casefold())
                if linked_source:
                    declared_sources.append(linked_source)
            for source_id in dict.fromkeys(value for value in declared_sources if value):
                known = self.conn.execute("SELECT id FROM sources WHERE id=? AND deleted_at IS NULL", (source_id,)).fetchone()
                if not known:
                    continue
                self.conn.execute(
                    """INSERT OR IGNORE INTO page_sources(page_id,source_id,source_path,locator,created_at)
                       VALUES(?,?,?,'',datetime('now'))""",
                    (page_id, source_id, source_paths.get(source_id, "")),
                )
            fts_missing = self.fts_available and not self.conn.execute("SELECT 1 FROM wiki_fts WHERE page_id=?", (page_id,)).fetchone()
            if self.fts_available and (changed or fts_missing):
                self.conn.execute("DELETE FROM wiki_fts WHERE page_id=?", (page_id,))
                self.conn.execute("INSERT INTO wiki_fts(title,type,path,content,page_id) VALUES(?,?,?,?,?)",
                                  (title, page_type, str(path), compiler_plain_text(content), page_id))
        stale_paths = set(existing) - set(page_ids)
        for stale in stale_paths:
            page_id = int(existing[stale]["id"])
            self.conn.execute("DELETE FROM chunks WHERE page_id=?", (page_id,))
            self.conn.execute("DELETE FROM page_sources WHERE page_id=?", (page_id,))
            self.conn.execute("DELETE FROM page_evidence WHERE page_id=?", (page_id,))
            self.conn.execute("DELETE FROM embeddings WHERE page_id=?", (page_id,))
            self.conn.execute("DELETE FROM wiki_pages WHERE id=?", (page_id,))
            if self.fts_available:
                self.conn.execute("DELETE FROM wiki_fts WHERE page_id=?", (page_id,))
        self._clear_ambiguous_page_ids()
        stable_targets = {row["stable_id"]: row["id"] for row in self.conn.execute(
            "SELECT id,stable_id FROM wiki_pages WHERE stable_id IS NOT NULL"
        )}
        self.conn.execute("DELETE FROM links")
        link_count = 0
        for path, source_id in page_ids.items():
            for target in wiki_links(Path(path).read_text(encoding="utf-8")):
                key = normalize_name(target)
                # An untyped Wiki link cannot distinguish two methods, or a
                # method and a dataset, sharing a name. Never choose arbitrarily.
                # A unique canonical title takes precedence over alias matches.
                if re.fullmatch(r"paper:[0-9a-f]{64}|(?:method|dataset|topic):[0-9a-f]{16}", target):
                    targets = {stable_targets[target]} if target in stable_targets else set()
                else:
                    targets = title_targets.get(key) or alias_targets.get(key, set())
                if len(targets) == 1:
                    target_id = next(iter(targets))
                    if target_id != source_id:
                        cursor = self.conn.execute("INSERT OR IGNORE INTO links(source_id,target_id,relation) VALUES(?,?,?)", (source_id, target_id, "REFERENCES"))
                        link_count += cursor.rowcount
        # Legacy entity pages did not carry sources[] in frontmatter. Propagate
        # provenance across explicit Wiki links after direct mappings are known.
        for _ in range(3):
            self.conn.execute(
                """INSERT OR IGNORE INTO page_sources(page_id,source_id,source_path,locator,created_at)
                   SELECT l.source_id,ps.source_id,ps.source_path,ps.locator,datetime('now')
                   FROM links l JOIN page_sources ps ON ps.page_id=l.target_id
                   WHERE NOT EXISTS (
                     SELECT 1 FROM page_sources own WHERE own.page_id=l.source_id
                   )"""
            )
        self.conn.commit()
        return {"pages": len(pages), "links": link_count, "stale": len(stale_paths), "changed": changed_count,
                "unchanged": len(pages) - changed_count, "refreshed": changed_count,
                "reused": len(pages) - changed_count}

    def search(self, query: str, top_k: int = 8, source_id: str = "") -> List[Dict[str, Any]]:
        fetch_limit = max(top_k * 4, 16)
        scope = " AND page_id IN (SELECT page_id FROM page_sources WHERE source_id=?)" if source_id else ""
        args = [source_id] if source_id else []
        if self.fts_available:
            try:
                rows = self.conn.execute("SELECT title,type,path,content,page_id,bm25(wiki_fts) AS score FROM wiki_fts WHERE wiki_fts MATCH ?" + scope + " ORDER BY score LIMIT ?", (query, *args, fetch_limit)).fetchall()
            except sqlite3.OperationalError:
                rows = []
            if not rows:
                # Natural-language questions often contain stop words or punctuation.
                # A relaxed OR query keeps offline ask useful without pretending to do
                # semantic retrieval.
                stopwords = {"what", "which", "how", "why", "is", "are", "the", "a", "an", "in", "of", "to", "and", "or", "this", "that"}
                tokens = [term for term in _fallback_search_terms(query) if term not in stopwords]
                match = " OR ".join(_fts_quote(token) for token in tokens)
                if match:
                    rows = self.conn.execute("SELECT title,type,path,content,page_id,bm25(wiki_fts) AS score FROM wiki_fts WHERE wiki_fts MATCH ?" + scope + " ORDER BY score LIMIT ?", (match, *args, fetch_limit)).fetchall()
        else:
            like = "%" + query + "%"
            rows = self.conn.execute("SELECT wp.title,wp.type,wp.path,c.content,wp.id AS page_id,0 AS score FROM wiki_pages wp JOIN chunks c ON c.page_id=wp.id WHERE (c.content LIKE ? OR wp.title LIKE ?)" + scope + " LIMIT ?", (like, like, *args, fetch_limit)).fetchall()
        return [dict(row) for row in rows if not _is_placeholder_page(str(row["content"]))][:top_k]
