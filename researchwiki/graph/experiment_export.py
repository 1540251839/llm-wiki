"""Export the exact selected, source-verified experiment comparison; no model calls."""
from __future__ import annotations

import csv
import io
import json


COLUMNS = (
    "paper", "method", "task", "dataset", "dataset_version", "split",
    "metric", "unit", "reported_value", "backbone", "protocol", "aggregation",
    "seed_count", "experiment_type", "headers", "footnotes", "row_qualifiers",
    "verification_status", "source_id", "page", "table_id", "row", "column",
    "comparability",
)


def _text(value):
    if value is None or value == "":
        return "Not reported"
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def _rows(result):
    titles = {p["source_id"]: p["title"] for p in result["papers"]}
    for paper in result["papers"]:
        sid = paper["source_id"]
        record = next((r for r in paper["records"]
                       if r["experiment_id"] == result["selected"].get(sid)), None)
        pair_status = []
        for pair in result["comparisons"]:
            if sid not in (pair["left"], pair["right"]):
                continue
            other = pair["right"] if sid == pair["left"] else pair["left"]
            details = [pair["status"]]
            if pair["different"]:
                details.append("different: " + ", ".join(pair["different"]))
            if pair["missing"]:
                details.append("missing: " + ", ".join(pair["missing"]))
            pair_status.append(titles[other] + ": " + "; ".join(details))
        row = dict(paper=paper["title"], source_id=sid,
                   comparability=" | ".join(pair_status))
        if record and record.get("verification_status") == "located":
            ref = record["evidence_refs"][0]
            row.update(record)
            row.update(record.get("evaluation_protocol") or {})
            row.update(ref)
            row["paper"] = paper["title"]
            row["source_id"] = sid
            row["method"] = record["method_name"]
            row["reported_value"] = ref["quote"]
            row["comparability"] = " | ".join(pair_status)
        else:
            row["verification_status"] = "unavailable"
        yield {key: _text(row.get(key)) for key in COLUMNS}


def _csv_safe(value):
    # A paper title or table cell is untrusted content, not a spreadsheet formula.
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


def _latex(value):
    mapping = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%",
               "$": r"\$", "#": r"\#", "_": r"\_", "{": r"\{",
               "}": r"\}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}
    return "".join(mapping.get(ch, ch) for ch in value.replace("\r", " ").replace("\n", " "))


def export_comparison(result, format):
    rows = list(_rows(result))
    if format == "csv":
        stream = io.StringIO(newline="")
        writer = csv.DictWriter(stream, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows({k: _csv_safe(v) for k, v in row.items()} for row in rows)
        return "\ufeff" + stream.getvalue(), "text/csv; charset=utf-8", "experiment-comparison.csv"
    if format != "latex":
        raise ValueError("Unknown export format")
    fields = ("paper", "method", "dataset", "dataset_version", "split", "metric", "unit", "reported_value")
    lines = [
        "% Requires \\usepackage{booktabs}; choose a Unicode-capable engine for non-ASCII text.",
        "% Reported values are original PDF cell strings, not normalized scores.",
        "% Compare only when the listed experimental conditions permit comparison.",
        r"\begin{tabular}{p{3.0cm}p{2.0cm}llllll}",
        r"\toprule",
        " & ".join(_latex(k.replace("_", " ").title()) for k in fields) + r" \\",
        r"\midrule",
    ]
    for row in rows:
        lines.append(" & ".join(_latex(row[k]) for k in fields) + r" \\")
    lines.extend([r"\bottomrule", r"\end{tabular}", "", "% Provenance and Comparability (all selected records):"])
    for row in rows:
        # Keep comments on a single line; no source text is interpreted as TeX code.
        metadata = "; ".join(k + "=" + row[k] for k in COLUMNS if k not in fields)
        lines.append("% " + row["paper"].replace("\r", " ").replace("\n", " ") + ": " +
                     metadata.replace("\r", " ").replace("\n", " "))
    return "\n".join(lines) + "\n", "text/plain; charset=utf-8", "experiment-comparison.tex"
