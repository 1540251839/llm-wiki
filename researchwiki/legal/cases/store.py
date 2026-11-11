"""LeCaRD case corpus storage and explicit, explainable Chinese lexical retrieval.

Cases are retrieval references, never verified legal norms. Query cases and
candidate-pool associations are stored separately to prevent leakage and the
misinterpretation of unlabeled documents as irrelevant.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
import re
import sqlite3
from typing import Any, Mapping

_CJK = re.compile(r"[\u3400-\u9fff]+|[A-Za-z0-9]+")
_MAX_DOCS = 1500  # showcase, not a scalable full-corpus retrieval engine


def tokens(value: str) -> Counter[str]:
    terms: Counter[str] = Counter()
    for hit in _CJK.findall((value or "").lower()):
        if re.match(r"^[\u3400-\u9fff]", hit):
            for n in (2, 3):
                for i in range(max(0, len(hit) - n + 1)):
                    terms[hit[i:i + n]] += 1
        elif len(hit) > 1:
            terms[hit] += 1
    return terms


def _text(value: Any, limit: int = 20000) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def case_from_lecard(value: Mapping, *, source_member: str, archive_name: str) -> dict:
    """Convert an official candidate JSON, preserving field-level provenance."""
    title = _text(value.get("writName") or value.get("ajName"), 300)
    facts = _text(value.get("ajjbqk"), 12000)
    full = _text(value.get("qw"), 100000)
    if not title or not (facts or full):
        raise ValueError("candidate is missing its source title or case text")
    external_id = _text(value.get("writId") or value.get("ajId"), 128)
    original = json.dumps({key: val for key, val in value.items() if key not in {"_member", "_archive"}}, ensure_ascii=False, sort_keys=True)
    digest = hashlib.sha256(original.encode("utf-8")).hexdigest()
    case_key = external_id or digest
    return {
        "case_id": "lecard:" + hashlib.sha256(case_key.encode("utf-8")).hexdigest(),
        "external_id": external_id, "record_hash": digest,
        "title": title, "facts": facts or full[:12000],
        "outcome": _text(value.get("pjjg"), 4000), "full_text": full,
        "charges": value.get("crime") if isinstance(value.get("crime"), list) else [],
        "issues": [],  # original LeCaRD candidate JSON does not provide gold issue labels
        "dataset": "LeCaRD", "archive_name": archive_name,
        "source_member": source_member,
    }


class CaseStore:
    def __init__(self, connection: sqlite3.Connection):
        self.conn = connection
        self.conn.executescript("""
          CREATE TABLE IF NOT EXISTS legal_case_documents (
            case_id TEXT PRIMARY KEY, external_id TEXT, record_hash TEXT NOT NULL,
            title TEXT NOT NULL, facts TEXT NOT NULL, outcome TEXT NOT NULL,
            full_text TEXT NOT NULL, charges TEXT NOT NULL, issues TEXT NOT NULL,
            dataset TEXT NOT NULL, archive_name TEXT NOT NULL,
            source_member TEXT NOT NULL, added_at TEXT NOT NULL
          );
          CREATE TABLE IF NOT EXISTS legal_case_queries (
            query_id TEXT PRIMARY KEY, query_text TEXT NOT NULL,
            charges TEXT NOT NULL
          );
          CREATE TABLE IF NOT EXISTS legal_case_pools (
            query_id TEXT NOT NULL, case_id TEXT NOT NULL,
            PRIMARY KEY(query_id,case_id)
          );
          CREATE INDEX IF NOT EXISTS idx_legal_pool_case ON legal_case_pools(case_id);
        """)

    def add_query(self, query: Mapping) -> bool:
        query_id = str(query.get("ridx") or query.get("query_id") or "").strip()
        text = _text(query.get("q") or query.get("query_text"), 15000)
        if not query_id or not text:
            return False
        charges = query.get("crime") or query.get("charge_labels") or []
        with self.conn:
            self.conn.execute("""INSERT INTO legal_case_queries VALUES(?,?,?)
                ON CONFLICT(query_id) DO UPDATE SET query_text=excluded.query_text,charges=excluded.charges""",
                (query_id, text, json.dumps(charges if isinstance(charges, list) else [], ensure_ascii=False)))
        return True

    def add_case(self, record: Mapping, *, query_id: str = "") -> str:
        row = case_from_lecard(record, source_member=str(record.get("_member", "")),
                               archive_name=str(record.get("_archive", "")))
        existing = self.conn.execute("SELECT record_hash FROM legal_case_documents WHERE case_id=?",
                                     (row["case_id"],)).fetchone()
        if existing and existing[0] != row["record_hash"]:
            raise ValueError("one document identifier maps to multiple source texts")
        with self.conn:
            self.conn.execute("""INSERT OR IGNORE INTO legal_case_documents VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (row["case_id"], row["external_id"], row["record_hash"], row["title"],
                 row["facts"], row["outcome"], row["full_text"],
                 json.dumps(row["charges"], ensure_ascii=False),
                 json.dumps(row["issues"], ensure_ascii=False), row["dataset"],
                 row["archive_name"], row["source_member"], datetime.now(timezone.utc).isoformat()))
            if query_id:
                self.conn.execute("INSERT OR IGNORE INTO legal_case_pools VALUES(?,?)",
                                  (query_id, row["case_id"]))
        return row["case_id"]

    def count(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM legal_case_documents").fetchone()[0])

    def query_count(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM legal_case_queries").fetchone()[0])

    def queries(self, limit: int = 10) -> list[dict]:
        rows = self.conn.execute("""SELECT q.query_id,q.query_text,q.charges,
            (SELECT COUNT(*) FROM legal_case_pools p WHERE p.query_id=q.query_id) AS pool_size
            FROM legal_case_queries q ORDER BY q.query_id LIMIT ?""",
            (max(1, min(limit, 100)),)).fetchall()
        return [{"query_id": r[0], "query_text": r[1], "charges": json.loads(r[2]),
                 "pool_size": int(r[3])} for r in rows]

    def get(self, case_id: str) -> dict:
        row = self.conn.execute("""SELECT case_id,external_id,record_hash,title,facts,outcome,
            full_text,charges,issues,dataset,archive_name,source_member FROM legal_case_documents
            WHERE case_id=?""", (case_id,)).fetchone()
        if row is None:
            raise KeyError(case_id)
        columns = ("case_id", "external_id", "record_hash", "title", "facts", "outcome",
                   "full_text", "charges", "issues", "dataset", "archive_name", "source_member")
        result = dict(zip(columns, row))
        result["charges"] = json.loads(result["charges"])
        result["issues"] = json.loads(result["issues"])
        result["source_label"] = "LeCaRD 原始候选文书（刑事司法案例）"
        result["is_legal_authority"] = False
        return result

    def search(self, query: str, *, top_k: int = 10, query_id: str = "") -> dict:
        query = (query or "").strip()
        if not query or len(query) > 15000:
            raise ValueError("case query must contain 1..15000 characters")
        if not 1 <= top_k <= 50:
            raise ValueError("top_k must be 1..50")
        pool_warning = ""
        if query_id:
            pool_size = self.conn.execute("SELECT COUNT(*) FROM legal_case_pools WHERE query_id=?", (query_id,)).fetchone()[0]
            if not pool_size:
                pool_warning = "该查询的官方候选池尚未建立映射；已回退到已导入案例的全库检索。"
                query_id = ""
        if query_id:
            rows = self.conn.execute("""SELECT d.case_id,d.title,d.facts,d.outcome,d.charges,d.issues,
                d.archive_name,d.source_member,d.dataset FROM legal_case_documents d
                JOIN legal_case_pools p ON p.case_id=d.case_id WHERE p.query_id=? LIMIT ?""",
                (query_id, _MAX_DOCS)).fetchall()
        else:
            rows = self.conn.execute("""SELECT case_id,title,facts,outcome,charges,issues,
                archive_name,source_member,dataset FROM legal_case_documents LIMIT ?""",
                (_MAX_DOCS,)).fetchall()
        q_terms = tokens(query)
        if not q_terms:
            return {"items": [], "total_scanned": len(rows), "ranking": "lexical_bm25_demo"}
        fields = []
        dfs: Counter[str] = Counter()
        for row in rows:
            weighted = tokens((row[1] + " ") * 3 + row[2][:9000] + " " + row[4].replace('"', ' '))
            length = sum(weighted.values())
            fields.append((row, weighted, length))
            dfs.update({term: 1 for term in q_terms if term in weighted})
        avg_len = max(1, sum(n for _, _, n in fields) / max(len(fields), 1))
        scored = []
        for row, termfreq, n in fields:
            score, overlap = 0., []
            for term in q_terms:
                tf = termfreq.get(term, 0)
                if not tf:
                    continue
                idf = math.log(1 + (len(rows) - dfs[term] + 0.5) / (dfs[term] + 0.5))
                score += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * n / avg_len))
                if len(overlap) < 8:
                    overlap.append(term)
            if score > 0:
                scored.append((score, row, overlap))
        scored.sort(key=lambda hit: (-hit[0], hit[1][0]))
        items = []
        for rank, (score, row, overlap) in enumerate(scored[:top_k], 1):
            items.append({"case_id": row[0], "title": row[1], "facts": row[2][:800],
                          "outcome": row[3][:400], "charges": json.loads(row[4]),
                          "issues": json.loads(row[5]), "dataset": row[8],
                          "archive_name": row[6], "source_member": row[7],
                          "score": round(score, 4), "rank": rank, "matched_terms": overlap,
                          "ranking_signal": "bm25_char_ngrams", "is_legal_authority": False})
        return {"items": items, "total_scanned": len(rows), "ranking": "lexical_bm25_demo",
                "note": (pool_warning + " 匹配得分不是相似概率；LeCaRD 为刑事司法类案数据，不能替代现行公安执法依据。").strip(),
                "pool_mode": "fixed_candidate_pool" if query_id else "imported_corpus"}
