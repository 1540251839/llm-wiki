"""Bounded, inspectable ranking. Scores express relevance, never evidence truth."""
from __future__ import annotations

import math
import os
import json
import re
import urllib.request
from typing import Any, Dict, List, Optional, Sequence, Tuple


def finite_number(value: Any, default: float, minimum: float = 0.0, maximum: float = 1.0) -> float:
    if isinstance(value, bool):
        return default
    try:
        number = float(value)
        return max(minimum, min(maximum, number)) if math.isfinite(number) else default
    except (TypeError, ValueError):
        return default


def evidence_key(item: Dict[str, Any]) -> str:
    if item.get("retrieval_key"):
        return str(item["retrieval_key"])
    if item.get("source_id") and item.get("page_number") is not None:
        return "raw:{source_id}:{page_number}:{char_start}:{char_end}".format(**item)
    return "wiki:" + str(item.get("page_id") or item.get("id") or "")


def fuse_rankings(rankings: Sequence[Tuple[str, Sequence[Dict[str, Any]], float]],
                  rank_constant: int = 60) -> List[Dict[str, Any]]:
    """Weighted RRF with per-signal deduplication and an attainable [0,1] scale.

    Empty/disabled signals contribute no normalization weight. Keep the raw RRF
    score as well; consumers must not interpret either as confidence in a fact.
    """
    constant = int(finite_number(rank_constant, 60, 1, 1000))
    active = [(signal, rows, finite_number(weight, 0, 0, 100))
              for signal, rows, weight in rankings if rows]
    denominator = sum(weight for _, _, weight in active) / (constant + 1)
    fused: Dict[str, Dict[str, Any]] = {}
    for signal, candidates, weight in active:
        if weight <= 0:
            continue
        seen = set()
        for candidate in candidates:
            key = evidence_key(candidate)
            if key == "wiki:" or key in seen:
                continue
            seen.add(key)
            rank = len(seen)
            item = fused.setdefault(key, {**candidate, "hybrid_score": 0.0,
                    "retrieval_signals": [], "signal_ranks": {}, "signal_scores": {}})
            if not item.get("content") and candidate.get("content"):
                item["content"] = candidate["content"]
            item["hybrid_score"] += weight / (constant + rank)
            if signal not in item["retrieval_signals"]:
                item["retrieval_signals"].append(signal)
            item["signal_ranks"][signal] = rank
            item["signal_scores"][signal] = candidate.get("vector_score", candidate.get("score"))
    values = sorted(fused.values(), key=lambda item: (-item["hybrid_score"],
                    str(item.get("title") or "").casefold(), evidence_key(item)))
    for item in values:
        item["normalized_retrieval_score"] = item["hybrid_score"] / denominator if denominator else 0.0
        item["score"] = item["hybrid_score"]
        item["retrieval"] = "hybrid_rrf"
    return values


class RerankClient:
    """Optional /rerank adapter. No enabled flag, endpoint and model: no request."""
    def __init__(self, config: Optional[Dict[str, Any]] = None):
        value = config if isinstance(config, dict) else {}
        self.request_meter = value.get("_request_meter")
        self.enabled = value.get("enabled") is True
        self.base_url = str(value.get("base_url") or "").rstrip("/")
        self.model = str(value.get("model") or "").strip()
        self.api_key = str(value.get("api_key") or os.environ.get("RERANK_API_KEY") or "").strip()
        self.timeout = finite_number(value.get("timeout_seconds"), 15, 1, 120)
        self.max_candidates = int(finite_number(value.get("max_candidates"), 40, 1, 100))
        self.max_document_chars = int(finite_number(value.get("max_document_chars"), 4000, 256, 16000))

    @property
    def available(self) -> bool:
        return self.enabled and bool(self.base_url and self.model)

    def rerank(self, query: str, candidates: Sequence[Dict[str, Any]]) -> List[float]:
        if not self.available:
            raise RuntimeError("rerank_not_configured")
        documents = [str(item.get("content") or "")[:self.max_document_chars] for item in candidates]
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        endpoint = self.base_url if self.base_url.endswith("/rerank") else self.base_url + "/rerank"
        body = json.dumps({"model": self.model, "query": query, "documents": documents,
                           "top_n": len(documents), "return_documents": False}).encode("utf-8")
        request = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
        hold = self.request_meter.reserve_external("rerank", len(body)) if self.request_meter else 0
        payload = None
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read(2_000_001).decode("utf-8"))
        finally:
            if self.request_meter:
                usage = payload.get("usage") if isinstance(payload, dict) else None
                self.request_meter.record_external_usage("rerank", usage, hold)

        rows = payload.get("results")
        if not isinstance(rows, list) or len(rows) != len(documents):
            raise ValueError("incomplete_rerank_response")
        scores: List[Optional[float]] = [None] * len(documents)
        for row in rows:
            index, score = row.get("index"), row.get("relevance_score")
            if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(scores) or scores[index] is not None:
                raise ValueError("invalid_rerank_index")
            if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(score) or not 0 <= score <= 1:
                raise ValueError("invalid_rerank_score")
            scores[index] = float(score)
        if any(score is None for score in scores):
            raise ValueError("missing_rerank_score")
        return [float(score) for score in scores]


def _terms(text: str) -> set:
    value = text.casefold()
    terms = set(re.findall(r"[a-z0-9][a-z0-9_-]+", value))
    for run in re.findall(r"[\u3400-\u9fff]+", value):
        terms.update(run[index:index + 2] for index in range(len(run) - 1))
    return terms


def redundancy(left: Dict[str, Any], right: Dict[str, Any]) -> float:
    """Exact span overlap plus lexical Jaccard; not a semantic-equivalence test."""
    a, b = _terms(str(left.get("content") or "")), _terms(str(right.get("content") or ""))
    lexical = len(a & b) / len(a | b) if a | b else 0.0
    left_sources = {source.get("source_id") for source in left.get("sources") or [] if source.get("source_id")}
    right_sources = {source.get("source_id") for source in right.get("sources") or [] if source.get("source_id")}
    if left_sources and right_sources and left_sources.isdisjoint(right_sources):
        # Independent studies can report the same finding. Similar wording
        # across papers is less redundant than repeated windows of one paper.
        lexical *= 0.5
    overlap = 0.0
    # Overlapping raw retrieval windows are redundant; a claim and its source
    # are still separate evidence types and retain separate citation identities.
    if left.get("evidence_type") == right.get("evidence_type") == "raw_excerpt":
        for first in left.get("sources") or []:
            for second in right.get("sources") or []:
                if first.get("source_id") == second.get("source_id") and first.get("page_number") == second.get("page_number"):
                    start = max(int(first.get("char_start", 0)), int(second.get("char_start", 0)))
                    end = min(int(first.get("char_end", 0)), int(second.get("char_end", 0)))
                    length = min(int(first.get("char_end", 0)) - int(first.get("char_start", 0)),
                                 int(second.get("char_end", 0)) - int(second.get("char_start", 0)))
                    overlap = max(overlap, max(0, end - start) / max(1, length))
    return max(lexical, overlap)


def rank_evidence(question: str, candidates: Sequence[Dict[str, Any]], top_k: int,
                  config: Optional[Dict[str, Any]] = None, *, allow_type_quota: bool = True,
                  apply_wiki_boost: bool = True) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    settings = config if isinstance(config, dict) else {}
    ranking = settings.get("ranking") if isinstance(settings.get("ranking"), dict) else {}
    client = RerankClient(settings.get("rerank"))
    candidates = list(candidates)
    limit = client.max_candidates if client.available else 200
    pool = candidates[:limit]
    if limit >= 2:
        for kind in ("supported_claim", "raw_excerpt"):
            if not any(item.get("evidence_type") == kind for item in pool):
                alternate = next((item for item in candidates[limit:] if item.get("evidence_type") == kind), None)
                if alternate:
                    pool[-1] = alternate
    candidates = pool
    scores = None
    status = "disabled" if not client.enabled else "not_configured"
    if client.available and candidates:
        # All candidates receive the same scoring policy; never silently set
        # the unsubmitted candidates' rerank score to zero.
        try:
            scores = client.rerank(question, candidates)
            status = "applied"
        except Exception:
            status = "unavailable_fallback"  # Do not leak URLs, credentials or echoed excerpts.
    rw = finite_number(ranking.get("rerank_weight"), 0.6) if scores is not None else 0.0
    iw = finite_number(ranking.get("retrieval_weight"), 0.3)
    sw = finite_number(ranking.get("source_weight"), 0.1)
    if rw + iw + sw <= 0:
        iw = 1.0
    boost = finite_number(ranking.get("wiki_boost"), 0.05, 0, 0.2)
    ranked = []
    for index, candidate in enumerate(candidates):
        retrieval_score = finite_number(candidate.get("normalized_retrieval_score"), 0.0)
        # Source score is locator completeness, not scientific correctness.
        source_score = 1.0 if candidate.get("sources") and all(source.get("source_hash_verified")
                        for source in candidate["sources"]) else 0.0
        rerank_score = scores[index] if scores is not None else None
        base = ((rerank_score or 0) * rw + retrieval_score * iw + source_score * sw) / (rw + iw + sw)
        wiki = boost if apply_wiki_boost and candidate.get("evidence_type") == "supported_claim" else 0.0
        final = min(1.0, base + wiki)
        ranked.append({**candidate, "ranking_score": final,
                       "ranking_details": {"rerank": rerank_score, "retrieval": retrieval_score,
                         "source_locator": source_score, "wiki_boost": wiki,
                         "composite": final, "rerank_status": status,
                         "score_is_truth_probability": False}})
    ranked.sort(key=lambda item: (-item["ranking_score"], evidence_key(item)))
    selected = []
    diversity = finite_number(ranking.get("mmr_lambda"), 0.75)
    maximum_redundancy = {evidence_key(item): 0.0 for item in ranked}
    while ranked and len(selected) < top_k:
        best = max(range(len(ranked)), key=lambda index: (
            diversity * ranked[index]["ranking_score"] - (1 - diversity) * maximum_redundancy[evidence_key(ranked[index])], -index))
        item = ranked.pop(best)
        item["ranking_details"]["mmr_score"] = diversity * item["ranking_score"] - (1 - diversity) * maximum_redundancy[evidence_key(item)]
        selected.append(item)
        for remaining in ranked:
            key = evidence_key(remaining)
            maximum_redundancy[key] = max(maximum_redundancy[key], redundancy(remaining, item))
    # Hybrid should retain both evidence types when space permits. This is a
    # coverage policy, not a claim that one is more scientifically reliable.
    if allow_type_quota and top_k >= 2 and selected:
        for kind in ("supported_claim", "raw_excerpt"):
            if not any(item.get("evidence_type") == kind for item in selected):
                alternative = next((item for item in ranked if item.get("evidence_type") == kind), None)
                if alternative:
                    selected[-1] = alternative
    return selected, {"rerank_status": status, "candidates": len(candidates),
                      "selected": len(selected), "diversity": "lexical_and_span_mmr"}
