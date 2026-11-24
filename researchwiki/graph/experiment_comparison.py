"""Comparability decisions are made on a selected measurement from each paper."""
from itertools import combinations, groupby

HARD = ("task", "dataset", "dataset_version", "split", "metric", "unit", "protocol", "aggregation")
DESIGN = ("backbone", "seed_count", "experiment_type", "header_context", "notes", "row_qualifiers")
LOWER_IS_BETTER = {"MAE", "RMSE"}


def _settings(record):
    values = {**record, **record["evaluation_protocol"]}
    # Retain every printed column qualifier. Unknown modifiers such as a class
    # label must never silently collapse two different operating conditions.
    labels = record["evidence_refs"][0]["headers"]
    values["header_context"] = tuple(" ".join(x.casefold().split()) for x in labels)
    values["notes"] = tuple(record["evidence_refs"][0].get("footnotes", []))
    if values.get("experiment_type") == "other":
        values["experiment_type"] = None
    normalized = {key: v.strip().casefold() if isinstance(v, str) else v for key, v in values.items()}
    for key, value in normalized.items():
        if isinstance(value, str) and value in {"", "-", "–", "—", "n/a", "na", "unknown", "not reported", "未报告", "未说明"}:
            normalized[key] = None
    return normalized


def comparability(left, right):
    if not left or not right or any(x["verification_status"] != "located" for x in (left, right)):
        return {"status": "unknown", "missing": ["verified_cell"], "different": []}
    a, b = _settings(left), _settings(right)
    keys = HARD + DESIGN
    missing = [k for k in keys if a.get(k) is None or b.get(k) is None]
    different = [k for k in keys if k not in missing and a[k] != b[k]]
    if any(k in HARD for k in different):
        status = "incomparable"
    elif not missing and not different:
        status = "strict"
    elif any(k in missing for k in ("metric", "dataset", "split")):
        status = "unknown"
    else:
        status = "partial"
    return {"status": status, "missing": missing, "different": different}


def compare_measurements(papers, selected):
    comparisons = []
    picks = {}
    for paper in papers:
        source_id = paper["source_id"]
        records = {r["experiment_id"]: r for r in paper["records"]}
        choice = selected.get(source_id)
        if choice and choice not in records:
            raise ValueError("所选实验单元格已失效或不属于该论文")
        picks[source_id] = records.get(choice) if choice else next(iter(records.values()), None)
    for a, b in combinations(picks, 2):
        comparisons.append({"left": a, "right": b, **comparability(picks[a], picks[b])})
    ranking = []
    if comparisons and all(pair["status"] == "strict" for pair in comparisons):
        ranking = sorted(picks, key=lambda sid: picks[sid]["value"],
                         reverse=next(iter(picks.values()))["metric"] not in LOWER_IS_BETTER)
    ranking_groups = []
    rank = 1
    for value, members in groupby(ranking, key=lambda sid: picks[sid]["value"]):
        source_ids = list(members)
        ranking_groups.append({"rank": rank, "value": value, "source_ids": source_ids})
        rank += len(source_ids)
    return {"papers": papers, "selected": {sid: r["experiment_id"] if r else None for sid, r in picks.items()},
            "comparisons": comparisons, "ranking": ranking, "ranking_groups": ranking_groups}
