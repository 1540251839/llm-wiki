"""Extract reported results from physical PDF cells; persist independent sidecars."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import threading
from dataclasses import asdict
from pathlib import Path
from ..models import ExperimentRecord

from ..parsing.tables import TABLE_PARSER, read_tables, metric_name, verify_cached_grids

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
_SPREAD = re.compile(r"standard deviation|\bstd\b|\bSD\b|标准差", re.I)
_CACHE_LOCK = threading.Lock()
_CONDITION_NAMES = {alias: key for key, names in _FIELDS.items() if key not in {"method_name", "method_variant"}
                    for alias in names}
_CONDITION = re.compile(r"(?:^|[;；|:：,，]\s*|\.\s+)(" +
                        "|".join(re.escape(a) for a in sorted(_CONDITION_NAMES, key=len, reverse=True)) +
                        r")\s*[:：=]\s*([^;；|,，。]+?)(?=[;；|,，。]|\.(?:\s|$)|$)", re.I)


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


def _table_conditions(table, datasets, caption_ref, notes):
    values = {}
    if len(datasets) == 1:
        ref = ({"kind": "subcaption", "quote": table["subcaption"], "page": table["page"]}
               if table.get("subcaption") else caption_ref)
        values["dataset"] = [(datasets[0], ref)]
    for ref in [caption_ref, *notes, *table.get("condition_text", [])]:
        for match in _CONDITION.finditer(ref["quote"]):
            key = _CONDITION_NAMES[match[1].casefold()]
            values.setdefault(key, []).append((match[2].strip(), ref))
    # Conflicting statements about a condition cannot establish equivalence.
    # Physical row/column labels may still explicitly identify a specific cell.
    consistent = {k: items for k, items in values.items() if len({v.casefold() for v, _ in items}) == 1}
    return ({k: items[0][0] for k, items in consistent.items()},
            {k: [ref for _, ref in items] for k, items in consistent.items()})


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
    # Field anchors use physical cells or explicit labels on this same table.
    coordinates = {id(c): (i, j) for i, row in enumerate(rows) for j, c in enumerate(row)}
    def printed_cell(c):
        i, j = coordinates[id(c)]
        return {"kind": "cell", "row": i, "column": j, "quote": c["text"], "bbox": c["bbox"]}
    caption_ref = {"kind": "caption", "quote": caption, "page": table["page"]}
    notes = [{"kind": "footnote", "quote": note, "page": table["page"]} for note in table["footnotes"]]
    datasets = _caption_datasets(table)
    conditions, condition_refs = _table_conditions(table, datasets, caption_ref, notes)
    for row_index, row in enumerate(rows[first:], first):
        context = dict(conditions)
        context_refs = dict(condition_refs)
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
                    context_refs.setdefault("row_qualifiers", []).append(printed_cell(cell))
                    fields_valid &= cell["matches_pdf"] and all(h["matches_pdf"] for h in header)
            for key, aliases in _FIELDS.items():
                if header and header[-1]["text"].casefold() in aliases:
                    context[key] = cell["text"]
                    context_refs[key] = [printed_cell(header[-1]), printed_cell(cell)]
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
            field_refs = dict(context_refs)
            for heading in chain:
                label = heading["text"]
                matched = next((name for name in datasets if label.casefold() == name.casefold()), None)
                if matched:
                    scope["dataset"] = matched
                    field_refs["dataset"] = [printed_cell(heading)]
                if _SPLIT.fullmatch(label):
                    scope["split"] = label
                    field_refs["split"] = [printed_cell(heading)]
                # Dataset and protocol names from multi-level headings must be explicit.
                for key in ("dataset", "dataset_version", "split", "task", "backbone", "protocol", "aggregation"):
                    for alias in _FIELDS[key]:
                        match = re.fullmatch(re.escape(alias) + r"\s*[:=]\s*(.+)", label, re.I)
                        if match:
                            scope[key] = match[1]
                            field_refs[key] = [printed_cell(heading)]
            unit = "percent" if numeric[2] or any("%" in h for h in labels) else None
            if not unit and re.search(r"(?:all (?:scores|metrics|values) (?:are|as)|unit\s*[:=])\s*(?:fractions?|proportions?)\b", caption, re.I):
                unit = "fraction"
            seed = scope.get("seed_count", "")
            ref = {"source_id": table["source_id"], "table_id": table["table_id"], "page": table["page"], "row": row_index, "column": column,
                   "bbox": cell["bbox"], "quote": cell["text"], "headers": labels,
                   "caption": caption, "subcaption": table.get("subcaption", ""), "footnotes": table["footnotes"], "parser": TABLE_PARSER}
            status = "located" if (table["status"] == "located" and cell["matches_pdf"] and
                                   fields_valid and all(h["matches_pdf"] for h in chain)) else "pending_review"
            std = None
            spread_refs = [item for item in [caption_ref, *notes] if _SPREAD.search(item["quote"])]
            if numeric[3] and spread_refs:
                std = float(numeric[3])
            protocol = {key: scope[key] for key in ("backbone", "protocol", "aggregation") if scope.get(key)}
            protocol["row_qualifiers"] = qualifiers
            if numeric[3]:
                protocol["reported_spread"] = numeric[3]
            category = _category(caption)
            if re.search(r"(?:^|[ -])(?:w/o|without)\s", scope["method_name"], re.I):
                category = "ablation"
            field_refs["value"] = [printed_cell(cell)]
            field_refs["metric"] = [printed_cell(h) for h in chain if metric_name(h["text"])]
            field_refs["header_context"] = [printed_cell(h) for h in chain]
            if unit:
                unit_refs = [printed_cell(c) for c in [cell, *chain] if "%" in c["text"]]
                field_refs["unit"] = unit_refs or [caption_ref]
            if table["footnotes"]:
                field_refs["notes"] = notes
            if category != "other":
                field_refs["experiment_type"] = (field_refs["method_name"] if category == "ablation"
                                                  and _category(caption) != "ablation" else [caption_ref])
            if std is not None:
                field_refs["std"] = [printed_cell(cell), *spread_refs]
            ref["fields"] = field_refs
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


def read_cache(root, source_id, *, pdf_content=None):
    path = cache_path(root, source_id)
    if path.is_file():
        try:
            value = json.loads(path.read_bytes())
            payload = value["payload"]
            if (payload["source_id"] == source_id and payload["parser"] == TABLE_PARSER
                    and value["digest"] == _checksum(payload)):
                # Older sidecars already contain the same verified grid. Recover
                # field-level anchors from that grid without changing the file.
                if pdf_content is not None:
                    verify_cached_grids(pdf_content, payload["tables"], source_id)
                if pdf_content is not None or any(not r["evidence_refs"][0].get("fields") for r in payload["records"]):
                    payload["records"] = [r for t in payload["tables"] for r in records_for_table(t)]
                return payload
        except (IndexError, KeyError, ValueError, OSError, RuntimeError, TypeError):
            pass
    return {"source_id": source_id, "parser": TABLE_PARSER, "tables": [], "records": [], "available": False}


def extract_tables(root, path, source_id):
    with _CACHE_LOCK:
        return _extract_tables(root, path, source_id)


def _extract_tables(root, path, source_id):
    content = checked_pdf(path, source_id)
    cached = read_cache(root, source_id, pdf_content=content)
    if cached["available"]:
        return cached
    tables = read_tables(content, source_id)
    payload = {"source_id": source_id, "parser": TABLE_PARSER, "tables": tables, "available": True,
               "records": [record for table in tables for record in records_for_table(table)]}
    target = cache_path(root, source_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent, delete=False) as pending:
            temporary = Path(pending.name)
            json.dump({"payload": payload, "digest": _checksum(payload)}, pending, ensure_ascii=False, allow_nan=False)
            pending.flush()
            os.fsync(pending.fileno())
        # Windows refuses rename/unlink while our own file handle is open.
        # Close first, then re-check the immutable original before publication.
        checked_pdf(path, source_id)
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return payload
