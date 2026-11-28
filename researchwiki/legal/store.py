"""Legal tables on the existing Database.conn; no independent platform or index.

This release serves exact approved articles. It intentionally does not put pending
legal text into ResearchWiki's general-purpose source-chunk index.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Dict, Mapping, Optional

from .ingestion.legal_document_parser import parse_law_pages
from .retrieval.article_exact import canonical_article_label
from .schema import LegalArticle, ParsedLaw, stable_id


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class LegalStore:
    def __init__(self, connection: sqlite3.Connection,
                 parser_check: Callable[[Path, str, str], bool]):
        self.conn = connection
        self.parser_check = parser_check
        # Caller owns the connection; it must not contain a pending unrelated transaction.
        if connection.in_transaction:
            raise ValueError("initialize LegalStore outside an active transaction")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS legal_versions (
                law_version_id TEXT PRIMARY KEY,
                source_id TEXT NOT NULL,
                raw_path TEXT NOT NULL,
                payload TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                review_status TEXT NOT NULL CHECK(review_status IN
                    ('pending_review','approved','rejected','needs_review')),
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS legal_articles (
                article_id TEXT PRIMARY KEY,
                law_version_id TEXT NOT NULL REFERENCES legal_versions(law_version_id) ON DELETE CASCADE,
                article_label TEXT NOT NULL,
                payload TEXT NOT NULL,
                UNIQUE(law_version_id, article_label)
            );
            CREATE INDEX IF NOT EXISTS legal_article_lookup ON legal_articles(article_label,law_version_id);
            CREATE TABLE IF NOT EXISTS legal_review_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                law_version_id TEXT NOT NULL,
                decision TEXT NOT NULL,
                reviewer TEXT NOT NULL,
                reason TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
        """)

    def _rows(self, sql: str, params=()):
        cursor = self.conn.execute(sql, params)
        names = [column[0] for column in cursor.description]
        return [dict(zip(names, tuple(row))) for row in cursor.fetchall()]

    def _one(self, version_id: str):
        rows = self._rows("SELECT * FROM legal_versions WHERE law_version_id=?", (version_id,))
        if not rows:
            raise KeyError("unknown legal version")
        return rows[0]

    def source_valid(self, row: Dict) -> bool:
        try:
            raw = Path(row["raw_path"])
            payload = json.loads(row["payload"])
            return (raw.is_file() and hashlib.sha256(raw.read_bytes()).hexdigest() == row["source_id"]
                    and bool(self.parser_check(raw, payload["parser_id"], payload["parser_version"])))
        except (OSError, ValueError, KeyError):
            return False

    def save_law(self, parsed: ParsedLaw, pages: Mapping[int, str], raw_path: Path) -> Dict:
        raw_path = Path(raw_path).resolve(strict=True)
        if hashlib.sha256(raw_path.read_bytes()).hexdigest() != parsed.source_id:
            raise ValueError("source hash mismatch")
        expected = parse_law_pages(pages, parsed.metadata, parsed.source_id,
                                   parsed.parser_id, parsed.parser_version)
        if expected != parsed:
            raise ValueError("article content, IDs or source spans differ from the parsed original")
        payload = parsed.model_dump(mode="json")
        fingerprint = stable_id("extraction", payload)
        previous = self._rows("SELECT * FROM legal_versions WHERE law_version_id=?", (parsed.law_version_id,))
        if previous and previous[0]["fingerprint"] == fingerprint:
            if not self.source_valid(previous[0]):
                raise ValueError("stored source or parser no longer valid; restore it or reparse")
            return {"law_version_id": parsed.law_version_id, "review_status": previous[0]["review_status"],
                    "article_count": len(parsed.articles), "reused": True}
        status = "needs_review" if previous else "pending_review"
        now = datetime.now(timezone.utc).isoformat()
        with self.conn:
            self.conn.execute("""INSERT INTO legal_versions VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(law_version_id) DO UPDATE SET source_id=excluded.source_id,
                raw_path=excluded.raw_path,payload=excluded.payload,fingerprint=excluded.fingerprint,
                review_status=excluded.review_status,updated_at=excluded.updated_at""",
                (parsed.law_version_id, parsed.source_id, str(raw_path), _json(payload), fingerprint, status, now))
            self.conn.execute("DELETE FROM legal_articles WHERE law_version_id=?", (parsed.law_version_id,))
            self.conn.executemany("INSERT INTO legal_articles VALUES(?,?,?,?)",
                                 [(item.article_id, item.law_version_id, item.article_label,
                                   item.model_dump_json()) for item in parsed.articles])
            self.conn.execute("INSERT INTO legal_review_events(law_version_id,decision,reviewer,reason,created_at) VALUES(?,?,?,?,?)",
                              (parsed.law_version_id, status, "import", "new or changed extraction; approval not inherited", now))
        return {"law_version_id": parsed.law_version_id, "review_status": status,
                "article_count": len(parsed.articles), "reused": False}

    def review_version(self, version_id: str, decision: str, reason: str,
                       *, reviewer: str, verified_source: bool = False) -> Dict:
        if decision not in {"approved", "rejected", "needs_review"}:
            raise ValueError("unsupported review decision")
        if not reason.strip() or not reviewer.strip():
            raise ValueError("review reason and server-assigned reviewer are required")
        row = self._one(version_id)
        payload = ParsedLaw.model_validate_json(row["payload"])
        if decision == "approved":
            meta = payload.metadata
            if not verified_source or not self.source_valid(row):
                raise ValueError("explicit source review and unchanged source/parser are required")
            if not meta.source_url.startswith(("https://", "http://")) or not meta.issuer.strip():
                raise ValueError("publisher and original source URL are required for approval")
            if meta.effective_from is None or meta.status not in {"current", "historical", "not_yet_effective"}:
                raise ValueError("unverified or draft legal effect cannot be approved for this prototype")
            if meta.status == "historical" and meta.effective_to is None:
                raise ValueError("historical version requires a reviewed end of effect")
        now = datetime.now(timezone.utc).isoformat()
        with self.conn:
            self.conn.execute("UPDATE legal_versions SET review_status=?,updated_at=? WHERE law_version_id=?",
                              (decision, now, version_id))
            self.conn.execute("INSERT INTO legal_review_events(law_version_id,decision,reviewer,reason,created_at) VALUES(?,?,?,?,?)",
                              (version_id, decision, reviewer, reason.strip(), now))
        return {"law_version_id": version_id, "review_status": decision}

    def list_laws(self, *, include_pending: bool = False, limit: int = 50, offset: int = 0):
        if not 1 <= limit <= 200 or offset < 0:
            raise ValueError("invalid pagination")
        where = "" if include_pending else " WHERE review_status='approved'"
        rows = self._rows("SELECT * FROM legal_versions" + where + " ORDER BY law_version_id LIMIT ? OFFSET ?", (limit, offset))
        return [{"law_version_id": row["law_version_id"], "source_id": row["source_id"],
                 "metadata": json.loads(row["payload"])["metadata"], "review_status": row["review_status"],
                 "source_valid": self.source_valid(row)} for row in rows]

    def version(self, version_id: str, *, include_pending: bool = False) -> Dict:
        row = self._one(version_id)
        if not include_pending and (row["review_status"] != "approved" or not self.source_valid(row)):
            raise KeyError("version has no currently valid approval")
        return {"law": ParsedLaw.model_validate_json(row["payload"]), "review_status": row["review_status"]}

    def exact(self, law_name: str, article_label: str, *, as_of: Optional[date] = None) -> Dict:
        label = canonical_article_label(article_label)
        target = (law_name.strip().removeprefix("《").removesuffix("》"))
        if not target:
            raise ValueError("law name is required for exact lookup")
        when = as_of or date.today()
        rows = self._rows("""SELECT v.*,a.payload AS article_payload FROM legal_articles a
                            JOIN legal_versions v USING(law_version_id)
                            WHERE a.article_label=? AND v.review_status='approved'""", (label,))
        hits = []
        for row in rows:
            bundle = ParsedLaw.model_validate_json(row["payload"])
            meta = bundle.metadata
            if target not in [meta.law_name] + meta.aliases:
                continue
            if meta.status not in ({"current", "historical"} if as_of else {"current"}):
                continue
            if (meta.effective_from is None or when < meta.effective_from
                    or meta.effective_to is not None and when >= meta.effective_to or not self.source_valid(row)):
                continue
            article = LegalArticle.model_validate_json(row["article_payload"])
            hits.append({"hit_id": article.article_id, "source_id": bundle.source_id,
                         "source_span_ids": [span.source_span_id for span in article.spans],
                         "document_title": meta.law_name, "doc_version": meta.version_label,
                         "metadata": meta.model_dump(mode="json"), "article": article.model_dump(mode="json"),
                         "review_status": "approved", "retrieval_signals": ["article_exact"]})
        hits.sort(key=lambda hit: hit["hit_id"])
        return {"match_status": "unique" if len(hits) == 1 else "ambiguous" if hits else "not_found",
                "as_of": when.isoformat(), "items": hits,
                "warning": "时点筛选只定位文本版本，不自动决定个案法律适用。"}
