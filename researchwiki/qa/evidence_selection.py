"""Select original, already located evidence before assigning citation numbers."""
from __future__ import annotations

import math
import re
from collections import Counter

from ..retrieval.ranking import redundancy
from .retrieval import query_terms


FACETS = {
    "method": ("方法", "原理", "机制", "method", "architecture", "mechanism", "approach"),
    "experiments": ("实验", "评估", "结果", "数据集", "experiment", "dataset", "result", "evaluat", "accuracy", "f1"),
    "limitations": ("局限", "限制", "不足", "limitation", "weakness", "shortcoming", "drawback"),
}


def _located(span):
    start, end = span.get("char_start"), span.get("char_end")
    return (bool(span.get("source_id")) and span.get("source_hash_verified") is True
            and isinstance(start, int) and isinstance(end, int) and 0 <= start < end
            and isinstance(span.get("page_number"), int) and span["page_number"] > 0
            and len(span.get("evidence_text") or "") == end - start)


def select_evidence(plan, candidates, top_k, source_ids=None):
    """A bounded, model-free selector; rank features never become evidence text."""
    scopes = set(source_ids) if source_ids is not None else None
    terms = set(query_terms(plan["standalone_question"]))
    targets = set(plan.get("target_sections", [])) & FACETS.keys()
    prepared = []
    seen_keys = set()
    frequencies = Counter()
    for item in candidates:
        key = item.get("retrieval_key")
        spans = item.get("sources") or []
        kind = item.get("evidence_type")
        if not key or key in seen_keys or not spans or kind not in ("raw_excerpt", "supported_claim"):
            continue
        if kind == "supported_claim" and item.get("verification_status") != "supported":
            continue
        owners = {s.get("source_id") for s in spans}
        if not all(_located(s) for s in spans):
            continue
        if scopes is not None and not owners <= scopes:
            continue
        seen_keys.add(key)
        child = item.get("matched_child") or {}
        body = str(child.get("content") or item.get("content") or "").casefold()
        heading = str(item.get("section") or spans[0].get("section") or "").casefold()
        # Whole Latin tokens avoid spurious short-word matches inside unrelated words.
        words = set(re.findall(r"[a-z0-9][a-z0-9_-]*", body))
        hits = {t for t in terms if (t in words if t.isascii() else t in body)}
        facets = {t for t in targets if any(term in body or term in heading for term in FACETS[t])}
        frequencies.update(hits)
        prepared.append((item, owners, hits, facets))

    weights = {t: 1 + math.log((len(prepared) + 1) / (frequencies[t] + 1)) for t in sorted(terms)}
    total_weight = sum(weights.values()) or 1
    selected, represented, coverage = [], set(), set()
    remaining = list(range(len(prepared)))
    overlap = dict.fromkeys(remaining, 0.0)
    while remaining and len(selected) < top_k:
        def priority(index):
            _, owners, hits, facets = prepared[index]
            relevance = sum(weights[t] for t in sorted(hits)) / total_weight
            fresh_facets = {(s, f) for s in owners for f in facets} - coverage
            # Explicitly scoped papers get a first seat if evidence is available.
            unrepresented = bool(scopes and owners - represented)
            score = (relevance + 0.35 / (1 + index) + 0.15 * bool(fresh_facets) - 0.45 * overlap[index])
            return unrepresented, score, -index

        index = max(remaining, key=priority)
        remaining.remove(index)
        item, owners, _, facets = prepared[index]
        represented.update(owners)
        coverage.update((s, f) for s in owners for f in facets)
        selected.append(item)
        for other in remaining:
            overlap[other] = max(overlap[other], redundancy(item, prepared[other][0]))

    return selected, {"stage": "evidence_selection", "status": "completed", "candidates": len(prepared),
                      "selected": len(selected), "covered_sections": sorted({f for _, f in coverage}),
                      "extra_model_calls": 0}
