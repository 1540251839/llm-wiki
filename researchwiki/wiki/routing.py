"""Source-owned Wiki entity routing.

Paper pages keep all source-specific claims. Derived Method/Dataset/Topic pages
are navigation/aggregation views selected from already extracted records and
verified claim associations. This policy never invents content or changes a
Claim's verification status.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Callable, Dict, Iterable, Set

from ..models import EntityMention, method_categories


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
    "our model", "our method", "our approach", "our proposed model", "the proposed model",
    "本文模型", "本文方法", "我们的方法", "我们的模型",
}
_ROUTINE_METHOD_NAMES = {
    "concatenation", "feature concatenation", "vector concatenation", "element-wise addition",
    "linear layer", "fully connected layer", "input layer", "hidden layer", "output layer",
    "learning rate", "batch size", "number of epochs", "拼接", "特征拼接", "向量拼接",
    "全连接层", "线性层", "输入层", "隐藏层", "输出层", "学习率", "批大小", "训练轮数",
}


def method_category_metadata(rows):
    """Aggregate navigation labels by source, retaining contradictory readings."""
    by_source = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        source_id = row.get("source_id")
        categories = method_categories(row.get("categories"))
        if not isinstance(source_id, str) or not source_id or not categories:
            continue
        entry = by_source.setdefault(source_id, {"source_id": source_id,
                                     "paper_title": str(row.get("paper_title") or ""), "categories": []})
        entry["categories"] = method_categories(entry["categories"] + categories)
    sources = [by_source[key] for key in sorted(by_source)]
    concrete = {cat for row in sources for cat in row["categories"] if cat != "other"}
    return {
        "method_category": next(iter(concrete)) if len(concrete) == 1 else "other",
        "method_category_status": "conflict" if len(concrete) > 1 else "suggested" if concrete else "unclassified",
        "method_category_sources": sources,
    }


def catalog_headings(record, document):
    """Resolve a curator's optional index terms against the actual first page."""
    rows = record.get("headings", [])
    if not isinstance(rows, list) or not document.pages:
        return {}

    def normalized(text):
        return " ".join(unicodedata.normalize("NFKC", text).casefold().split())

    front = normalized(document.pages[0].text)
    matches = {kind: [] for kind in KINDS}
    for row in rows:
        if not isinstance(row, dict):
            continue
        kind, name, phrase = (row.get(key) for key in ("type", "name", "phrase"))
        if (not isinstance(kind, str) or kind not in matches or not isinstance(name, str)
                or not _usable_name(name) or re.search(r"[\[\]<>\n\r|#]", name)
                or not isinstance(phrase, str) or not 2 <= len(phrase.strip()) <= 180):
            continue
        needle = normalized(phrase)
        # Chinese subject terms may be embedded in unsegmented sentences.
        start = "" if re.match(r"[\u3400-\u9fff]", needle) else r"(?<!\w)"
        end = "" if re.search(r"[\u3400-\u9fff]$", needle) else r"(?!\w)"
        if re.search(start + re.escape(needle) + end, front):
            matches[kind].append(name.strip())
    if not any(matches.values()):
        return {}
    return {"topics": list(dict.fromkeys(matches["topic"])),
            "methods": [EntityMention(name) for name in dict.fromkeys(matches["method"])],
            "datasets": [EntityMention(name) for name in dict.fromkeys(matches["dataset"])]}


def _usable_name(value: Any) -> bool:
    name = str(value or "").strip()
    normalized = re.sub(r"\s+", " ", name.casefold()).strip(" .,:;:：-_")
    return bool(normalized and len(name) <= 180
                and any(char.isalnum() for char in name)
                and normalized not in _GENERIC_NAMES
                and not re.fullmatch(r"(?:(?:one|two|three|four|several|multiple|\d+) )?"
                                     r"(?:(?:public|real[- ]world|benchmark) )+datasets?", normalized))


def select_wiki_entities(
    paper: Any,
    claims: Iterable[Dict[str, Any]],
    resolve: Callable[[str, str], Dict[str, Any]],
    granularity: str = "standard",
    shared_counts=None,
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
    shared_counts = shared_counts or {}
    context = " ".join(str(getattr(paper, name, "") or "") for name in
                       ("research_problem", "methodology", "experiment_info")).casefold()

    def add(kind: str, name: Any, score: int, claim_id: str = "") -> None:
        if kind not in KINDS or not _usable_name(name):
            return
        if kind == "method" and granularity != "exhaustive":
            term = unicodedata.normalize("NFKC", str(name)).casefold().strip()
            if term.replace("_", " ") in _ROUTINE_METHOD_NAMES or re.fullmatch(r"[a-zα-ω](?:_[a-z0-9]{1,2})?", term):
                return
        entity = resolve(kind, str(name).strip())
        identity = str(entity["canonical_id"])
        row = entries.setdefault(identity, {
            "id": identity, "kind": kind, "title": str(entity["name"]), "score": 0, "claim_count": 0,
        })
        if claim_id:
            pair = (identity, claim_id)
            if pair in claim_pairs:
                return
            claim_pairs.add(pair)
            row["claim_count"] += 1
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
                    score += 12 if kind == "dataset" else 1
                role = str(getattr(item, "role", "") or "").casefold()
                if kind=="method" and re.search(r"we propose|proposed (?:here|model|method)|our (?:model|method)|本文提出|核心方法|本研究提出",role):
                    score += 14
                elif kind == "method" and re.search(r"we (?:use|adopt|apply)\b|本文(?:使用|采用)|本研究(?:使用|采用)", role):
                    score += 5
                if re.search(r"related work|prior work|background only|相关工作|仅作背景",role):
                    score = 1
            title=str(getattr(paper,"title","")).casefold()
            if str(name).casefold() in title:
                score += 7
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
    for row in entries.values():
        if row["claim_count"]:
            row["score"] += 10 + min(2,row["claim_count"]-1)
        row["score"] += min(3,max(0,shared_counts.get(row["id"],1)-1))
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
