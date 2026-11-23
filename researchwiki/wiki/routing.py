"""Source-owned Wiki entity routing.

Paper pages keep all source-specific claims. Derived Method/Dataset/Topic pages
are navigation/aggregation views selected from already extracted records and
verified claim associations. This policy never invents content or changes a
Claim's verification status.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, Iterable, Set


KINDS = ("method", "dataset", "topic")
# Limits apply per uploaded deep-read paper, not per corpus. Other papers can
# contribute additional knowledge to the same canonical entity page.
PER_KIND_LIMITS = {
    "focused": {"method": 2, "dataset": 2, "topic": 2},
    "standard": {"method": 6, "dataset": 4, "topic": 5},
}
TOTAL_LIMITS = {"focused": 5, "standard": 12}
_KIND_ORDER = {"topic": 0, "method": 1, "dataset": 2}
_GENERIC_NAMES = {
    "method", "methods", "approach", "approaches", "model", "models",
    "dataset", "datasets", "benchmark", "benchmarks", "data",
    "topic", "topics", "research", "study", "paper", "papers", "experiment",
    "experiments", "result", "results", "task", "tasks", "framework",
    "方法", "模型", "数据", "数据集", "论文", "主题", "研究",
    "实验", "结论", "任务", "框架", "研究方法", "研究主题",
}


def _usable_name(value: Any) -> bool:
    name = str(value or "").strip()
    normalized = re.sub(r"\s+", " ", name.casefold()).strip(" .,:;:：-_")
    return bool(normalized and len(name) <= 180
                and any(char.isalnum() for char in name)
                and normalized not in _GENERIC_NAMES)


def select_wiki_entities(
    paper: Any,
    claims: Iterable[Dict[str, Any]],
    resolve: Callable[[str, str], Dict[str, Any]],
    granularity: str = "standard",
) -> Set[str]:
    """Select canonical entity IDs without changing or discarding Paper claims.

    "focused" retains at most five primary entities per paper; "standard"
    retains at most twelve substantive candidates; "exhaustive" retains all
    recognizable named candidates. Explicit supported-claim associations rank
    ahead of unreviewed extraction mentions. Ties are stable by identity.
    """
    if granularity not in {"focused", "standard", "exhaustive"}:
        raise ValueError("Unsupported Wiki extraction granularity")
    entries: Dict[str, Dict[str, Any]] = {}
    claim_pairs = set()
    context = " ".join(str(getattr(paper, name, "") or "") for name in
                       ("research_problem", "methodology", "experiment_info")).casefold()

    def add(kind: str, name: Any, score: int, claim_id: str = "") -> None:
        if kind not in KINDS or not _usable_name(name):
            return
        entity = resolve(kind, str(name).strip())
        identity = str(entity["canonical_id"])
        row = entries.setdefault(identity, {
            "id": identity, "kind": kind, "title": str(entity["name"]), "score": 0,
        })
        if claim_id:
            pair = (identity, claim_id)
            if pair in claim_pairs:
                return
            claim_pairs.add(pair)
            row["score"] += score
        else:
            # Repeated aliases in one extraction are not stronger evidence.
            row["score"] = max(row["score"], score)

    for kind, values in (
        ("method", paper.methods), ("dataset", paper.datasets), ("topic", paper.topics)
    ):
        for item in values:
            name = item if isinstance(item, str) else getattr(item, "name", "")
            if not _usable_name(name):
                continue
            score = 2 if kind == "topic" else 3
            if not isinstance(item, str):
                score += 2 if str(getattr(item, "description", "") or "").strip() else 0
                score += 2 if str(getattr(item, "principle", "") or "").strip() else 0
                score += 2 if str(getattr(item, "statistics", "") or "").strip() else 0
                score += 1 if str(getattr(item, "role", "") or "").strip() else 0
                if str(getattr(item, "usage_status", "") or "") in {"training", "testing", "validation", "benchmark"}:
                    score += 1
            if str(name).casefold() in context:
                score += 1
            add(kind, name, score)
    for claim in claims:
        if not isinstance(claim, dict):
            continue
        identifier = str(claim.get("claim_id") or "")
        if not identifier:
            continue
        for mention in claim.get("entities") or []:
            if isinstance(mention, dict):
                add(str(mention.get("type") or ""), mention.get("name"),
                    score=10, claim_id=identifier)

    if granularity == "exhaustive":
        return set(entries)
    selected: Set[str] = set()
    counts = {kind: 0 for kind in KINDS}
    caps, total = PER_KIND_LIMITS[granularity], TOTAL_LIMITS[granularity]
    ranked = sorted(entries.values(), key=lambda row: (
        -row["score"], _KIND_ORDER[row["kind"]], row["title"].casefold(), row["id"]
    ))
    for entry in ranked:
        if len(selected) >= total:
            break
        kind = entry["kind"]
        if counts[kind] >= caps[kind]:
            continue
        selected.add(entry["id"])
        counts[kind] += 1
    return selected
