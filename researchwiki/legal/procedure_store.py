"""Human-reviewed Procedure Wiki entries, backed by approved source spans."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import sqlite3

from .schema import Procedure
from .wiki.procedure_pages import render_procedure


class ProcedureStore:
    def __init__(self, connection: sqlite3.Connection, legal):
        self.conn = connection
        self.legal = legal
        self.conn.executescript("""
          CREATE TABLE IF NOT EXISTS legal_procedures (
            procedure_id TEXT PRIMARY KEY, name TEXT NOT NULL,
            case_domain TEXT NOT NULL, payload TEXT NOT NULL,
            review_status TEXT NOT NULL, updated_at TEXT NOT NULL
          );
          CREATE TABLE IF NOT EXISTS legal_procedure_reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            procedure_id TEXT NOT NULL, decision TEXT NOT NULL,
            reason TEXT NOT NULL, at TEXT NOT NULL
          );
        """)

    def _verified_articles(self, procedure: Procedure) -> dict:
        ids = {aid for r in procedure.requirements for aid in r.article_ids}
        results = {}
        for aid in ids:
            rows = self.legal._rows("SELECT law_version_id FROM legal_articles WHERE article_id=?", (aid,))
            if not rows:
                raise ValueError("procedure refers to an unknown law article")
            law = self.legal.version(rows[0]["law_version_id"])["law"]
            # Current approved sources only; historical applicability needs a separate review.
            if law.metadata.status != "current":
                raise ValueError("procedure references a noncurrent law version")
            for a in law.articles:
                if a.article_id == aid:
                    results[aid] = a
        # render_procedure performs exact source_span_id ↔ article checks.
        render_procedure(procedure, results)
        return results

    def upsert(self, procedure: Procedure) -> dict:
        self._verified_articles(procedure)
        now = datetime.now(timezone.utc).isoformat()
        payload = procedure.model_dump_json()
        row = self.conn.execute("SELECT payload,review_status FROM legal_procedures WHERE procedure_id=?",
                                (procedure.procedure_id,)).fetchone()
        if row and row[0] == payload:
            return {"procedure_id": procedure.procedure_id, "review_status": row[1], "reused": True}
        with self.conn:
            self.conn.execute("""INSERT INTO legal_procedures VALUES(?,?,?,?,?,?)
                ON CONFLICT(procedure_id) DO UPDATE SET name=excluded.name,case_domain=excluded.case_domain,
                payload=excluded.payload,review_status='pending_review',updated_at=excluded.updated_at""",
                (procedure.procedure_id, procedure.name, procedure.case_domain, payload, "pending_review", now))
        return {"procedure_id": procedure.procedure_id, "review_status": "pending_review", "reused": False}

    def review(self, procedure_id: str, decision: str, reason: str, *, verified_source: bool) -> dict:
        if decision not in {"approved", "needs_review", "rejected"} or not reason.strip():
            raise ValueError("a valid decision and reason are required")
        row = self.conn.execute("SELECT payload FROM legal_procedures WHERE procedure_id=?", (procedure_id,)).fetchone()
        if not row:
            raise KeyError(procedure_id)
        if decision == "approved":
            if not verified_source:
                raise ValueError("manual source verification is required")
            self._verified_articles(Procedure.model_validate_json(row[0]))
        now = datetime.now(timezone.utc).isoformat()
        with self.conn:
            self.conn.execute("UPDATE legal_procedures SET review_status=?,updated_at=? WHERE procedure_id=?",
                              (decision, now, procedure_id))
            self.conn.execute("INSERT INTO legal_procedure_reviews VALUES(NULL,?,?,?,?)",
                              (procedure_id, decision, reason.strip(), now))
        return {"procedure_id": procedure_id, "review_status": decision}

    def get(self, procedure_id: str, *, include_pending: bool = False) -> dict:
        row = self.conn.execute("SELECT payload,review_status FROM legal_procedures WHERE procedure_id=?",
                                (procedure_id,)).fetchone()
        if not row or row[1] != "approved" and not include_pending:
            raise KeyError(procedure_id)
        procedure = Procedure.model_validate_json(row[0])
        articles = self._verified_articles(procedure)
        sources = {aid: {"article_label": a.article_label, "text": a.text,
                         "source_span_ids": [s.source_span_id for s in a.spans]}
                   for aid, a in articles.items()}
        return {"procedure": procedure.model_dump(mode="json"), "review_status": row[1],
                "articles": sources}

    def list(self, *, include_pending: bool = False, query: str = "", limit: int = 100) -> list[dict]:
        rows = self.conn.execute("""SELECT procedure_id,name,case_domain,payload,review_status
            FROM legal_procedures ORDER BY name LIMIT ?""", (max(1, min(limit, 200)),)).fetchall()
        results = []
        for row in rows:
            if not include_pending and row[4] != "approved":
                continue
            if query and query not in row[1] and query not in row[3]:
                continue
            try:
                value = self.get(row[0], include_pending=include_pending)
            except (KeyError, ValueError):
                continue
            results.append({"procedure_id": row[0], "name": row[1], "case_domain": row[2],
                            "review_status": row[4], "requirement_count": len(value["procedure"]["requirements"])})
        return results
