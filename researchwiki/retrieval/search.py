from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..index.database import Database
from ..qa.retrieval import retrieve_evidence
from .ranking import finite_number, fuse_rankings
from .vector import EmbeddingClient, query_embedding, vector_search


DEFAULT_FUSION = {"rank_constant": 60, "keyword_weight": 0.3, "vector_weight": 0.7, "graph_weight": 0.05}


def fusion_settings(value: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    values = value if isinstance(value, dict) else {}
    result = {key: finite_number(values.get(key), default, 1 if key == "rank_constant" else 0,
                                1000 if key == "rank_constant" else 1)
              for key, default in DEFAULT_FUSION.items()}
    result["rank_constant"] = int(result["rank_constant"])
    if result["keyword_weight"] + result["vector_weight"] <= 0:
        result["keyword_weight"] = 1.0
    return result


def reciprocal_rank_fusion(rankings: Sequence[Tuple[str, Sequence[Dict[str, Any]], float]],
                          rank_constant: int = 60) -> List[Dict[str, Any]]:
    """Page-oriented compatibility API; raw score retained alongside normalization."""
    values = fuse_rankings(rankings, rank_constant)
    for value in values:
        if not value.get("page_id") and value.get("id"):
            value["page_id"] = int(value["id"])
    return values


def search(database: Database, query: str, top_k: int = 8,
           vector_config: Optional[Dict[str, Any]] = None,
           graph_expansion: bool = True, profile: str = "optimized",
           fusion_config: Optional[Dict[str, Any]] = None,
           embedding_context: Optional[Dict[str, Any]] = None, source_id: str = "") -> List[Dict[str, Any]]:
    """Overlap query embedding I/O with SQLite lexical recall on its owning thread.

    The worker only receives strings/config; it never touches the SQLite
    connection. A caller may reuse the one query vector for raw-source recall.
    """
    if not query.strip() or top_k <= 0:
        return []
    top_k = min(int(top_k), 100)
    recall_k = min(400, max(top_k * 4, 24))
    vector_config = vector_config if isinstance(vector_config, dict) else {}
    settings = fusion_settings(fusion_config)
    client = EmbeddingClient(vector_config)
    scope_args = {"source_id": source_id} if source_id else {}
    cached = embedding_context is not None and "query_vector" in embedding_context
    executor = ThreadPoolExecutor(max_workers=1) if not cached and client.available and settings["vector_weight"] > 0 else None
    future = executor.submit(query_embedding, query, vector_config) if executor else None
    try:
        weighted = retrieve_evidence(database, query, top_k=recall_k, profile=profile, **scope_args)
        lexical = database.search(query, top_k=recall_k, **scope_args)
        if cached:
            vectors = vector_search(database, query, vector_config, recall_k,
                                    query_vector=embedding_context["query_vector"], **scope_args)
        elif future:
            vector = future.result()
            if embedding_context is not None:
                embedding_context["query_vector"] = vector
                embedding_context["parallel_embedding"] = True
                embedding_context["vector_status"] = "available" if vector else "unavailable_fallback"
            vectors = vector_search(database, query, vector_config, recall_k, query_vector=vector, **scope_args)
        else:
            # Retain the adapter call for injected/offline implementations.
            vectors = vector_search(database, query, vector_config, recall_k, **scope_args) if settings["vector_weight"] > 0 else []
            if embedding_context is not None:
                embedding_context["query_vector"] = []
                embedding_context["parallel_embedding"] = False
                embedding_context["vector_status"] = "disabled" if not client.enabled else "not_configured"
    finally:
        if executor:
            executor.shutdown(wait=True)
    # Two keyword implementations share one keyword budget, rather than each
    # casting a full vote against the single semantic signal.
    rankings: List[Tuple[str, Sequence[Dict[str, Any]], float]] = [
        ("weighted_lexical", weighted, settings["keyword_weight"] / 2),
        ("fts", lexical, settings["keyword_weight"] / 2),
        ("vector", vectors, settings["vector_weight"]),
    ]
    if graph_expansion and settings["graph_weight"] > 0:
        seeds = reciprocal_rank_fusion(rankings, settings["rank_constant"])[:min(5, top_k)]
        related_candidates = []
        for seed in seeds:
            for related in database.related_pages(int(seed["page_id"]), limit=4, **scope_args):
                detail = database.get_wiki_page(int(related["id"])) or {}
                related_candidates.append({**related, "content": detail.get("content", ""), "page_id": related["id"]})
        rankings.append(("graph", related_candidates, settings["graph_weight"]))
    ranked = reciprocal_rank_fusion(rankings, settings["rank_constant"])[:top_k]
    for value in ranked:
        value["sources"] = database.get_page_sources(int(value["page_id"]))
    return ranked
