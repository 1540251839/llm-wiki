"""Extract reported results from physical PDF cells; persist independent sidecars."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
from dataclasses import asdict
from pathlib import Path
from ..models import ExperimentRecord

from ..parsing.tables import TABLE_PARSER, clean, read_tables, metric_name

_FIELDS = {
    "method_name": ("method", "model", "approach", "system", "方法", "模型"),
    "dataset": ("dataset", "corpus", "数据集"), "dataset_version": ("version", "dataset version", "数据版本"),
    "split": ("split", "partition", "数据划分"), "task": ("task", "任务"),
    "backbone": ("backbone", "encoder", "骨干"), "protocol": ("protocol", "evaluation protocol", "评估协议"),
    "method_variant": ("variant", "变体"), "seed_count": ("seeds", "seed count", "种子数"),
    "aggregation": ("aggregation", "averaging", "聚合方式"),
}
_NUMBER = r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)"
_RESULT = re.compile(rf"^({_NUMBER})\s*(%)?(?:\s*(?:±|\+/-)\s*({_NUMBER})\s*(%)?)?$")
_SPLIT = re.compile(r"^(?:(?:test|train|dev|validation)\s+)?(?:seen|unseen|test|train|dev|validation|cross.domain|in.domain|out.of.domain|zero.shot)$", re.I)


def _category(caption):
    if re.search(r"ablation|消融", caption, re.I):
        return "ablation"
    if re.search(r"robust|鲁棒", caption, re.I):
        return "robustness"
    if re.search(r"sensitivity|敏感", caption, re.I):
        return "sensitivity"
    if re.search(r"main results?|overall performance|results of comparison among different models|主实验", caption, re.I):
        return "main"
    return "other"


def _header_path(headers, cell):
    """Propagate a merged heading only where its physical box spans the data cell."""
    cx = (cell["bbox"][0] + cell["bbox"][2]) / 2
    chain = []
    for row in headers:
        matches = [h for h in row if h["bbox"] and h["text"] and h["bbox"][0] <= cx < h["bbox"][2]]
        if len(matches) == 1:
            chain.append(matches[0])
    return chain


def _caption_datasets(table):
    """Bind a printed dataset list or (a)/(b) subcaption to its own grid."""
    sub = re.fullmatch(r"\([a-z]\)\s+(.+?)\s+datasets?\.?", table.get("subcaption", ""), re.I)
    if sub:
        return [sub[1]]
    match = re.search(r"\b(?:on|for|across)\s+(?:the\s+)?([\w .,&–-]{1,100}?)\s+datasets?\b", table["caption"], re.I)
    if not match:
        return []
    names = [part.strip() for part in re.split(r",| & | and ", match[1], flags=re.I) if part.strip()]
    return names if all(name[:1].isupper() and len(name.split()) <= 5 for name in names) else []


def records_for_table(table):
    rows = table["rows"]
    first = next((i for i, row in enumerate(rows) if any(_RESULT.fullmatch(c["text"]) for c in row)), None)
    if not first:
        if table["status"] == "located":
            table["status"] = "pending_review"
        table["headers"] = []
        return []
    headers = rows[:first]
    table["headers"] = [[c["text"] for c in row] for row in headers]
    records = []
    caption = table["caption"]
    # Conditions may be named explicitly in a caption. Never borrow the first
    # dataset, seed or protocol mentioned elsewhere on the page.
    datasets = _caption_datasets(table)
    conditions = {"dataset": datasets[0]} if len(datasets) == 1 else {}
    for key, names in _FIELDS.items():
        if key not in {"method_name", "method_variant"}:
            aliases = "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))
            match = re.search(rf"(?:^|[;|]\s*|\.\s+)(?:{aliases})\s*[:=]\s*([^;|]+)", caption, re.I)
            if match:
                conditions[key] = match[1].strip().rstrip(".")
    for row_index, row in enumerate(rows[first:], first):
        context = dict(conditions)
        fields_valid = True
        qualifiers = {}
        for cell in row:
            if not cell["bbox"] or not cell["text"]:
                continue
            header = _header_path(headers, cell)
            if header and not any(metric_name(h["text"]) for h in header):
                label = header[-1]["text"].casefold()
                if not any(label in aliases for aliases in _FIELDS.values()):
                    qualifiers[" / ".join(h["text"] for h in header)] = cell["text"]
                    fields_valid &= cell["matches_pdf"] and all(h["matches_pdf"] for h in header)
            for key, aliases in _FIELDS.items():
                if header and header[-1]["text"].casefold() in aliases:
                    context[key] = cell["text"]
                    fields_valid &= cell["matches_pdf"] and all(h["matches_pdf"] for h in header)
        if not context.get("method_name"):
            continue
        for column, cell in enumerate(row):
            numeric = _RESULT.fullmatch(cell["text"])
            if not numeric or not cell["bbox"]:
                continue
            value = float(numeric[1])
            if not math.isfinite(value) or (numeric[3] and not math.isfinite(float(numeric[3]))):
                continue
            chain = _header_path(headers, cell)
            metrics = {metric_name(h["text"]) for h in chain} - {None}
            if len(metrics) != 1:
                continue
            labels = [h["text"] for h in chain]
            scope = dict(context)
            for label in labels:
                matched = next((name for name in datasets if label.casefold() == name.casefold()), None)
                if matched:
                    scope["dataset"] = matched
                if _SPLIT.fullmatch(label):
                    scope["split"] = label
                # Dataset and protocol names from multi-level headings must be explicit.
                for key in ("dataset", "dataset_version", "split", "task", "backbone", "protocol", "aggregation"):
                    for alias in _FIELDS[key]:
                        match = re.fullmatch(re.escape(alias) + r"\s*[:=]\s*(.+)", label, re.I)
                        if match:
                            scope[key] = match[1]
            unit = "percent" if numeric[2] or any("%" in h for h in labels) else None
            if not unit and re.search(r"(?:all (?:scores|metrics|values) (?:are|as)|unit\s*[:=])\s*(?:fractions?|proportions?)\b", caption, re.I):
                unit = "fraction"
            seed = scope.get("seed_count", "")
            ref = {"source_id": table["source_id"], "table_id": table["table_id"], "page": table["page"], "row": row_index, "column": column,
                   "bbox": cell["bbox"], "quote": cell["text"], "headers": labels,
                   "subcaption": table.get("subcaption", ""), "footnotes": table["footnotes"], "parser": TABLE_PARSER}
            status = "located" if (table["status"] == "located" and cell["matches_pdf"] and
                                   fields_valid and all(h["matches_pdf"] for h in chain)) else "pending_review"
            std = None
            if numeric[3] and re.search(r"standard deviation|\bstd\b|\bSD\b|标准差",
                                        " ".join([caption, *table["footnotes"]]), re.I):
                std = float(numeric[3])
            protocol = {key: scope[key] for key in ("backbone", "protocol", "aggregation") if scope.get(key)}
            protocol["row_qualifiers"] = qualifiers
            if numeric[3]:
                protocol["reported_spread"] = numeric[3]
            category = _category(caption)
            if re.search(r"(?:^|[ -])(?:w/o|without)\s", scope["method_name"], re.I):
                category = "ablation"
            records.append(asdict(ExperimentRecord(
                f'{table["table_id"]}-{row_index}-{column}', table["source_id"], scope["method_name"], metrics.pop(),
                value, scope.get("task"), scope.get("method_variant"), scope.get("dataset"),
                scope.get("dataset_version"), scope.get("split"), unit, std,
                int(seed) if re.fullmatch(r"[1-9]\d{0,5}", seed) else None, category, protocol, [ref], status)))
    if not records or all(item["verification_status"] == "pending_review" for item in records):
        table["status"] = "pending_review"
    return records


def checked_pdf(path, source_id):
    content = Path(path).read_bytes()
    if hashlib.sha256(content).hexdigest() != source_id:
        raise ValueError("论文原件哈希已变化，实验记录暂停使用")
    return content


def cache_path(root, source_id):
    if not re.fullmatch(r"[a-f0-9]{64}", source_id):
        raise ValueError("无效的论文标识")
    return Path(root) / "data" / "experiments" / (source_id + ".json")


def _checksum(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def read_cache(root, source_id):
    path = cache_path(root, source_id)
    if path.is_file():
        try:
            value = json.loads(path.read_bytes())
            payload = value["payload"]
            if (payload["source_id"] == source_id and payload["parser"] == TABLE_PARSER
                    and value["digest"] == _checksum(payload)):
                return payload
        except (KeyError, ValueError, OSError, TypeError):
            pass
    return {"source_id": source_id, "parser": TABLE_PARSER, "tables": [], "records": [], "available": False}


def extract_tables(root, path, source_id):
    content = checked_pdf(path, source_id)
    cached = read_cache(root, source_id)
    if cached["available"]:
        return cached
    tables = read_tables(content, source_id)
    payload = {"source_id": source_id, "parser": TABLE_PARSER, "tables": tables, "available": True,
               "records": [record for table in tables for record in records_for_table(table)]}
    target = cache_path(root, source_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent, delete=False) as pending:
        try:
            json.dump({"payload": payload, "digest": _checksum(payload)}, pending, ensure_ascii=False, allow_nan=False)
            pending.flush()
            os.replace(pending.name, target)
        finally:
            Path(pending.name).unlink(missing_ok=True)
    return payload
