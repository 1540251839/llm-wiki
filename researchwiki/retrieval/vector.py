from __future__ import annotations

import hashlib
import heapq
import json
import math
import os
import socket
import sqlite3
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Sequence

from ..index.database import Database
from .ranking import finite_number


class EmbeddingClient:
    """Minimal OpenAI-compatible embeddings client used only when enabled."""
    def __init__(self, config: Dict[str, Any]):
        config = config if isinstance(config, dict) else {}
        self.request_meter = config.get("_request_meter")
        self.enabled = config.get("enabled") is True
        self.provider = str(config.get("provider") or "openai").lower()
        self.model = str(config.get("model") or "text-embedding-3-small")
        self.base_url = str(config.get("base_url") or "https://api.openai.com/v1").rstrip("/")
        self.timeout_seconds = finite_number(config.get("timeout_seconds"), 60, 1, 120)
        self.api_key = str(config.get("api_key") or "").strip()
        if not self.api_key:
            provider_names = {"openai": ("OPENAI_API_KEY",), "deepseek": ("DEEPSEEK_API_KEY",),
                              "moonshot": ("MOONSHOT_API_KEY", "KIMI_API_KEY"), "kimi": ("KIMI_API_KEY", "MOONSHOT_API_KEY")}
            for name in ("EMBEDDING_API_KEY", *provider_names.get(self.provider, ())):
                if os.environ.get(name):
                    self.api_key = os.environ[name]
                    break

    @property
    def available(self) -> bool:
        # `local` is a keyless service on this machine, such as tools/bge_service.py.
        return self.enabled and (bool(self.api_key) or self.provider == "local")

    @property
    def index_identity(self) -> str:
        # Same model names at different providers can be incompatible spaces.
        return self.model + "@" + _content_hash(self.provider + "\0" + self.base_url)[:20]

    def embed(self, texts: Sequence[str]) -> List[List[float]]:
        if not self.available:
            raise RuntimeError("vector retrieval is enabled but no embedding API key is configured")
        body = json.dumps({"model": self.model, "input": list(texts)}).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        request = urllib.request.Request(self.base_url + "/embeddings", data=body, headers=headers, method="POST")
        hold = self.request_meter.reserve_external("embedding", len(body)) if self.request_meter else 0
        payload = None
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                payload = json.loads(response.read(8_000_001).decode("utf-8"))
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, socket.timeout) as exc:
            raise RuntimeError("embedding service unavailable") from exc
        finally:
            if self.request_meter:
                usage = payload.get("usage") if isinstance(payload, dict) else None
                self.request_meter.record_external_usage("embedding", usage, hold)
        rows = payload.get("data")
        if not isinstance(rows, list) or len(rows) != len(texts):
            raise RuntimeError("embedding response did not contain one vector per input")
        vectors: List[Optional[List[float]]] = [None] * len(texts)
        for row in rows:
            index = row.get("index")
            if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(texts) or vectors[index] is not None:
                raise RuntimeError("embedding response index is invalid")
            vector = _valid_vector(row.get("embedding"))
            if not vector:
                raise RuntimeError("embedding response contains an invalid vector")
            vectors[index] = vector
        if any(vector is None for vector in vectors) or len({len(vector) for vector in vectors if vector}) != 1:
            raise RuntimeError("embedding dimensions are inconsistent")
        return [list(vector) for vector in vectors if vector is not None]


def _content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _valid_vector(value: Any) -> List[float]:
    if not isinstance(value, list) or not value or len(value) > 65536:
        return []
    try:
        result = [float(number) for number in value]
        return result if all(math.isfinite(number) for number in result) and any(result) else []
    except (TypeError, ValueError):
        return []


def _cosine(left: Sequence[float], right: Sequence[float]) -> float:
    if len(left) != len(right) or not left:
        return 0.0
    numerator = sum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    similarity = numerator / (left_norm * right_norm) if left_norm and right_norm else 0.0
    return similarity if math.isfinite(similarity) else 0.0


def _wiki_text(row: Dict[str, Any]) -> str:
    from ..qa.retrieval import factual_text
    from ..wiki.markup import compiler_plain_text
    return str(row.get("title") or "") + "\n\n" + compiler_plain_text(factual_text(str(row.get("content") or "")))[:24000]


def _source_text(row: Dict[str, Any]) -> str:
    # Heading breadcrumbs influence semantic recall but are NOT source evidence.
    return ("\n\n".join(part for part in (
        str(row.get("title") or row.get("original_name") or ""),
        str(row.get("context_header") or ""), str(row.get("content") or "")) if part))


def _source_digest(row: Dict[str, Any]) -> str:
    return _content_hash(_source_text(row) + "\0" + str(row.get("source_hash") or "") + "\0" +
                         str(row.get("parser_id") or "") + "\0" + str(row.get("parser_version") or "") + "\0" + str(row.get("chunker_version") or ""))


def sync_vector_index(database: Database, config: Dict[str, Any]) -> Dict[str, Any]:
    """Explicitly enabled indexing; regular queries never embed the corpus."""
    config = config if isinstance(config, dict) else {}
    client = EmbeddingClient(config)
    if not client.enabled:
        return {"enabled": False, "indexed": 0, "source_indexed": 0, "skipped": 0}
    if not client.available:
        return {"enabled": True, "indexed": 0, "skipped": 0, "error": "embedding API key is not configured"}
    indexed, source_indexed, skipped = 0, 0, 0
    try:
        for page in database.list_wiki_pages(limit=10000):
            page_id = int(page["id"])
            detail = database.get_wiki_page(page_id) or {}
            text = _wiki_text({**detail, "title": page.get("title")})
            digest = _content_hash(text)
            existing = database.get_embedding_record(page_id)
            if existing and existing.get("model") == client.index_identity and existing.get("content_hash") == digest:
                skipped += 1
                continue
            vector = client.embed([text])[0]
            database.upsert_embedding(page_id, client.index_identity, vector, digest)
            indexed += 1
        if config.get("include_sources", True) is True:
            database.conn.execute("""CREATE TABLE IF NOT EXISTS source_embeddings (
                source_id TEXT NOT NULL, page_number INTEGER NOT NULL, chunk_index INTEGER NOT NULL,
                model TEXT NOT NULL, content_hash TEXT NOT NULL, vector TEXT NOT NULL,
                PRIMARY KEY(source_id,page_number,chunk_index))""")
            database.conn.execute("""DELETE FROM source_embeddings WHERE NOT EXISTS (
                SELECT 1 FROM source_chunks c JOIN sources s ON s.id=c.source_id
                WHERE c.source_id=source_embeddings.source_id AND c.page_number=source_embeddings.page_number
                AND c.chunk_index=source_embeddings.chunk_index AND s.deleted_at IS NULL)""")
            database.conn.commit()
            rows = database.conn.execute("""SELECT c.*,p.title,s.original_name FROM source_chunks c
                JOIN sources s ON s.id=c.source_id LEFT JOIN papers p ON p.id=c.source_id
                WHERE s.deleted_at IS NULL AND COALESCE(p.status,'')<>'DELETED'
                ORDER BY c.source_id,c.page_number,c.chunk_index""")
            batch_size = int(finite_number(config.get("batch_size"), 16, 1, 64))
            batch = []
            batch_chars = 0

            def flush_batch() -> int:
                if not batch:
                    return 0
                vectors = client.embed([text for _, _, text in batch])
                with database.conn:
                    for (key, digest, _), vector in zip(batch, vectors):
                        database.conn.execute("""INSERT INTO source_embeddings VALUES(?,?,?,?,?,?)
                            ON CONFLICT(source_id,page_number,chunk_index) DO UPDATE SET model=excluded.model,
                            content_hash=excluded.content_hash,vector=excluded.vector""",
                            (*key, client.index_identity, digest, json.dumps(vector)))
                count = len(batch)
                batch.clear()
                return count

            for value in rows:
                row = dict(value)
                key = (row["source_id"], row["page_number"], row["chunk_index"])
                digest = _source_digest(row)
                previous = database.conn.execute("SELECT model,content_hash FROM source_embeddings WHERE source_id=? AND page_number=? AND chunk_index=?", key).fetchone()
                if previous and previous["model"] == client.index_identity and previous["content_hash"] == digest:
                    skipped += 1
                    continue
                text = _source_text(row)
                if batch and (len(batch) >= batch_size or batch_chars + len(text) > 32000):
                    source_indexed += flush_batch()
                    batch_chars = 0
                batch.append((key, digest, text))
                batch_chars += len(text)
            source_indexed += flush_batch()
    except Exception:
        return {"enabled": True, "indexed": indexed, "source_indexed": source_indexed,
                "skipped": skipped, "error": "embedding_index_incomplete"}
    return {"enabled": True, "indexed": indexed, "source_indexed": source_indexed, "skipped": skipped, "model": client.model}


def query_embedding(query: str, config: Dict[str, Any]) -> List[float]:
    client = EmbeddingClient(config)
    if not client.available:
        return []
    try:
        return client.embed([query])[0]
    except Exception:
        return []


def vector_search(database: Database, query: str, config: Dict[str, Any], top_k: int,
                  query_vector: Optional[List[float]] = None, source_id: str = "") -> List[Dict[str, Any]]:
    client = EmbeddingClient(config)
    if not client.available:
        return []
    vector = query_embedding(query, config) if query_vector is None else query_vector
    if not vector:
        return []
    scored = []
    options = {"source_id": source_id} if source_id else {}
    for row in database.list_embeddings(client.index_identity, **options):
        if row.get("content_hash") != _content_hash(_wiki_text(row)):
            continue
        try:
            stored = _valid_vector(json.loads(str(row.get("vector") or "[]")))
        except (TypeError, ValueError):
            continue
        similarity = _cosine(vector, stored)
        if similarity <= 0:
            continue
        scored.append({"title": row.get("title"), "type": row.get("type"), "path": row.get("path"),
                       "content": row.get("content"), "page_id": row.get("page_id"), "score": -similarity,
                       "vector_score": similarity, "retrieval": "vector"})
    scored.sort(key=lambda value: (-value["vector_score"], str(value.get("title") or "").casefold()))
    return scored[:top_k]


def source_vector_search(database: Database, query: str, config: Dict[str, Any], top_k: int,
                         query_vector: Optional[List[float]] = None,
                         source_scope: Optional[set] = None) -> List[Dict[str, Any]]:
    config = config if isinstance(config, dict) else {}
    client = EmbeddingClient(config)
    if not client.available or config.get("include_sources", True) is not True:
        return []
    try:
        ids = sorted(source_scope or ())
        if source_scope is not None and not ids:
            return []
        restriction = " AND c.source_id IN (" + ",".join("?" for _ in ids) + ")" if ids else ""
        rows = database.conn.execute("""SELECT c.*,p.title,s.original_name,s.raw_path,s.sha256,
            e.content_hash AS embedding_hash,e.vector FROM source_embeddings e
            JOIN source_chunks c ON c.source_id=e.source_id AND c.page_number=e.page_number AND c.chunk_index=e.chunk_index
            JOIN sources s ON s.id=c.source_id LEFT JOIN papers p ON p.id=c.source_id
            WHERE e.model=? AND s.deleted_at IS NULL AND COALESCE(p.status,'')<>'DELETED'""" + restriction +
            " ORDER BY c.source_id,c.page_number,c.chunk_index", (client.index_identity, *ids))
    except sqlite3.OperationalError:
        return []  # Not built yet; a query never builds/charges the corpus.
    vector = query_embedding(query, config) if query_vector is None else query_vector
    if not vector:
        return []
    # Stream the SQLite scan and keep only top K vectors in memory. This is a
    # small local brute-force index, not a vector database or ANN accelerator.
    limit = max(1, min(400, int(top_k)))
    scored = []
    for sequence, value in enumerate(rows):
        row = dict(value)
        if source_scope is not None and row["source_id"] not in source_scope:
            continue
        if row["embedding_hash"] != _source_digest(row):
            continue
        try:
            stored = _valid_vector(json.loads(row.pop("vector")))
        except (TypeError, ValueError):
            continue
        similarity = _cosine(vector, stored)
        if similarity <= 0:
            continue
        row.update(vector_score=similarity, retrieval="source_vector", score=similarity)
        heapq.heappush(scored, (similarity, -sequence, row))
        if len(scored) > limit:
            heapq.heappop(scored)
    result = [row for _, _, row in scored]
    result.sort(key=lambda value: (-value["vector_score"], value["source_id"], value["page_number"], value["chunk_index"]))
    return result
