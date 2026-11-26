"""Offline Docling comparison on annotated pages and optional read-only managed PDFs."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

import pymupdf

from researchwiki.models import StructuredPaper
from researchwiki.parsing import docling_adapter as docling
from researchwiki.parsing.registry import parse_document, parse_for_paper


def make_layout_pdf(path):
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((45, 45), "Research layout study", fontsize=18)
        # Deliberately interleave columns in the PDF content stream.
        for x, y, text in [(45, 100, "Left first"), (300, 100, "Right first"),
                           (45, 125, "Left second"), (300, 125, "Right second")]:
            page.insert_text((x, y), text)
        page = doc.new_page()
        for x in (45, 160, 280):
            page.draw_line((x, 85), (x, 155))
        for y in (85, 120, 155):
            page.draw_line((45, y), (280, y))
        for x, y, text in [(50, 108, "Method"), (165, 108, "Score"),
                           (50, 142, "Alpha"), (165, 142, "92.5%")]:
            page.insert_text((x, y), text)
        page = doc.new_page()
        page.insert_text((45, 70), "Equation")
        page.insert_text((140, 140), "z = x + y")
        doc.save(path, no_new_id=True)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def compare(path, native, artifacts=None):
    content = path.read_bytes()
    sid = hashlib.sha256(content).hexdigest()
    items = docling.convert_pdf(content, artifacts)
    mode = "standard" if artifacts else "native"
    overlay = docling.aligned_structure(items, native, sid, docling.docling_version(), mode)
    pages = {page.number: page.text for page in native.pages}
    checked = 0
    states = Counter()
    for item in items:
        for entry in [item, *item.get("cells", [])]:
            if not entry["text"].strip():
                continue
            states[entry["alignment"]] += 1
            if entry["alignment"] == "located":
                span = pages[item["page_number"]][entry["char_start"]:entry["char_end"]]
                if " ".join(span.split()) == " ".join(entry["text"].split()):
                    checked += 1
    return {"source_id": sid, "pages": len(pages), "parser": native.parser_id, "parser_version": native.parser_version,
            "candidate_status": dict(states), "exact_source_readbacks": checked,
            "kinds": dict(Counter(i["kind"] for i in items))}, items


def fixture_metrics(path, native, items):
    labels = ["Left first", "Left second", "Right first", "Right second"]
    def reading_order(text):
        return [label for _, label in sorted((text.index(v), v) for v in labels if v in text)]
    expected = {(0, 0): "Method", (0, 1): "Score", (1, 0): "Alpha", (1, 1): "92.5%"}
    found = {(c["row"], c["column"]): c["text"] for i in items if i["kind"] == "table" and i["page_number"] == 2
             for c in i["cells"]}
    with pymupdf.open(path) as doc:
        native_cells = {(r, c): text for table in doc[1].find_tables().tables
                        for r, row in enumerate(table.extract()) for c, text in enumerate(row)}
    enhanced_text = "\n".join(i["text"] for i in items if i["page_number"] == 1)
    return {"expected_column_order": labels, "pymupdf_column_order": reading_order(native.pages[0].text),
            "docling_column_order": reading_order(enhanced_text), "expected_grid_cells": len(expected),
            "pymupdf_table_detector_correct_cells": sum(native_cells.get(k) == v for k, v in expected.items()),
            "docling_correct_grid_cells": sum(found.get(k) == v for k, v in expected.items()),
            "expected_display_formulas": 1,
            "docling_formula_blocks_page_3": sum(i["kind"] == "formula" and i["page_number"] == 3 for i in items)}


def main():
    os.environ["PYMUPDF_SUGGEST_LAYOUT_ANALYZER"] = "0"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, help="offline standard pipeline models (including formula models)")
    parser.add_argument("--root", type=Path, default=Path("."), help="ResearchWiki workspace for optional --source")
    parser.add_argument("--source", action="append", default=[], help="read-only managed PDF source SHA-256, repeatable")
    args = parser.parse_args()
    if args.artifacts and not args.artifacts.is_dir():
        parser.error("model directory does not exist")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "layout.pdf"
        make_layout_pdf(path)
        native = parse_document(path)
        overview, items = compare(path, native, args.artifacts)
        report = {"docling": docling.docling_version(), "mode": "standard" if args.artifacts else "native",
                  "pymupdf": pymupdf.VersionBind, "fixture": {**overview, **fixture_metrics(path, native, items)},
                  "papers": []}
        for sid in args.source:
            if not re.fullmatch(r"[0-9a-f]{64}", sid):
                parser.error("expected a full managed PDF source SHA-256")
            pdf = args.root / "raw" / "papers" / (sid + ".pdf")
            extraction = json.loads((args.root / "data" / "extractions" / (sid + ".json")).read_bytes())
            if hashlib.sha256(pdf.read_bytes()).hexdigest() != sid or extraction["source_hash"] != sid:
                parser.error("managed source or extraction hash mismatch")
            native = parse_for_paper(pdf, StructuredPaper.from_dict(extraction))
            entry, _ = compare(pdf, native, args.artifacts)
            if entry["source_id"] != sid:
                parser.error("managed source changed during comparison")
            report["papers"].append(entry)
        print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
