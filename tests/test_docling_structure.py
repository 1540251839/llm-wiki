"""Docling can describe structure; only the canonical PDF parser can locate evidence."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from benchmarks.docling_layout import make_layout_pdf
from researchwiki.app import delete_source, ingest
from researchwiki.config import load_config
from researchwiki.models import DocumentBlock, Page, ParsedDocument
from researchwiki.parsing import docling_adapter as adapter
from researchwiki.parsing.registry import parse_document
from researchwiki.web import create_app


def item(text, page=1, kind="text", bbox=None):
    return {"order": 1, "level": 1, "kind": kind, "text": text,
            "page_number": page, "bbox": bbox, "regions": [{"page_number": page, "bbox": bbox}]}


def test_unique_span_alignment_rejects_collisions_and_keeps_canonical_whitespace():
    original = "Same Same\nUnique   phrase\nacross lines\nScore: 92.5%."
    blocks = [DocumentBlock("b0", 1, "", "text", original, [1, 2, 150, 160], 0, len(original))]
    native = ParsedDocument(original, [Page(1, original)], blocks, parser_id="p", parser_version="v")
    table = item("", kind="table")
    table.update(rows=1, columns=2, cells=[{"text": "92.5%", "bbox": None}, {"text": "9", "bbox": None}])
    entries = [item("Unique phrase across lines", bbox=[2, 3, 20, 20]), item("Same"), item("Score", page=3),
               item("Score", bbox=[200, 200, 300, 300]), item("92.5"), item("core"), item("irrelevant"),
               item("Unique", page=None), table]
    pack = adapter.aligned_structure(entries, native, "digest", "2.153", "standard")
    assert pack["counts"] == {"items": 9, "text_candidates": 10, "located": 2}
    ref = pack["items"][0]
    assert original[ref["char_start"]:ref["char_end"]] == "Unique   phrase\nacross lines"
    assert entries[1]["alignment"] == "ambiguous"
    for invalid in entries[1:-1] + table["cells"][1:]:
        assert "char_start" not in invalid and "char_end" not in invalid
    cell = table["cells"][0]
    assert original[cell["char_start"]:cell["char_end"]] == "92.5%"
    assert native.pages[0].text == original


def test_structure_export_preserves_order_grid_and_page_regions():
    class Box:
        def to_top_left_origin(self, *, page_height):
            assert page_height == 200
            return SimpleNamespace(l=20., t=25., r=40., b=35.)
    prov = [SimpleNamespace(page_no=1, bbox=Box())]
    cell = SimpleNamespace(start_row_offset_idx=1, start_col_offset_idx=0, row_span=1, col_span=2,
                           row_header=True, column_header=False, text="Classifier", bbox=Box())
    table = SimpleNamespace(label=SimpleNamespace(value="table"), prov=prov,
                            data=SimpleNamespace(num_rows=2, num_cols=2, table_cells=[cell]))
    picture = SimpleNamespace(label=SimpleNamespace(value="picture"), prov=prov + prov)
    formula = SimpleNamespace(label=SimpleNamespace(value="formula"), prov=prov, text="a=b")
    doc = SimpleNamespace(iterate_items=lambda: [(table, 1), (picture, 1), (formula, 2)],
                          pages={1: SimpleNamespace(size=SimpleNamespace(height=200))})
    items = adapter.structure_items(doc)
    assert [(i["kind"], i["level"], i["order"]) for i in items] == [
        ("table", 1, 1), ("picture", 1, 2), ("formula", 2, 3)]
    assert items[0]["cells"] == [{"row": 1, "column": 0, "row_span": 1, "column_span": 2,
                                  "column_header": False, "row_header": True, "text": "Classifier",
                                  "bbox": [20., 25., 40., 35.]}]
    assert items[1]["page_number"] is None and len(items[1]["regions"]) == 2


def test_missing_optional_runtime_and_missing_artifacts(monkeypatch, tmp_path):
    monkeypatch.setattr(adapter, "docling_version", lambda: None)
    with pytest.raises(adapter.StructureUnavailable, match="缺少"):
        adapter.convert_pdf(b"pdf")
    monkeypatch.setattr(adapter, "docling_version", lambda: "2.153")
    with pytest.raises(adapter.StructureUnavailable, match="模型目录不存在"):
        adapter.convert_pdf(b"pdf", tmp_path / "missing")


def test_sidecar_web_publication_recovery_and_delete(tmp_path, monkeypatch):
    pdf = tmp_path / "layout.pdf"
    sid = make_layout_pdf(pdf)
    config = load_config(tmp_path)
    assert ingest(config, pdf, quality_mode="basic")["status"] == "indexed"
    raw = next((tmp_path / "raw" / "papers").glob(sid[:12] + "*"))
    extraction = tmp_path / "data" / "extractions" / (sid + ".json")
    original_extraction = extraction.read_bytes()
    wiki_md = {p: p.read_bytes() for p in (tmp_path / "wiki").rglob("*.md")}
    path = tmp_path / "data" / "docling_structure" / (sid + ".json")
    url = f"/api/documents/{sid}/structure"
    # An empty recovery queue must not race the first explicit generation for the ingest lock.
    drained = []
    monkeypatch.setattr("researchwiki.web.app._drain_ingest_queue", drained.append)
    app = create_app(tmp_path)
    with TestClient(app) as client:
        assert not client.get(url).json()["enabled"]
        assert client.post(url).status_code == 409 and not path.exists()
        app.state.config.parser["docling"] = {"enabled": True}
        monkeypatch.setattr(adapter, "docling_version", lambda: None)
        assert client.get(url).json()["installed"] is False
        assert client.post(url).status_code == 503 and not path.exists()

        items = [item("Left first"), item("z = x + y", page=3, kind="formula"), item("unknown", page=2)]
        monkeypatch.setattr(adapter, "docling_version", lambda: "2.test")
        def convert(content, artifacts):
            assert content == pdf.read_bytes() and not artifacts
            return deepcopy(items)
        monkeypatch.setattr(adapter, "convert_pdf", convert)
        result = client.post(url, params={"limit": 1}).json()
        assert result["counts"] == {"items": 3, "text_candidates": 3, "located": 2}
        assert len(result["items"]) == 1 and result["mode"] == "native"
        second = client.get(url, params={"offset": 1, "limit": 1}).json()["items"][0]
        ref = client.get(f"/api/documents/{sid}/evidence", params={
            "page": second["page_number"], "start": second["char_start"], "end": second["char_end"],
            "parser_id": result["parser_id"], "parser_version": result["parser_version"]}).json()
        assert ref["source_hash_verified"] and ref["text"] == "z = x + y"
        assert "char_start" not in client.get(url, params={"offset": 2}).json()["items"][0]
        cached = path.read_bytes()

        def fail(content, artifacts):
            raise adapter.StructureUnavailable("无法完成结构解析")
        monkeypatch.setattr(adapter, "convert_pdf", fail)
        assert client.post(url).status_code == 503 and path.read_bytes() == cached
        monkeypatch.setattr(adapter, "docling_version", lambda: None)
        assert client.get(url).json()["available"]
        path.write_text("{}", encoding="utf-8")
        assert client.get(url).json()["stale"]
        path.write_bytes(cached)
        raw.write_bytes(b"replaced")
        assert client.get(url).status_code == 409
        raw.write_bytes(pdf.read_bytes())
        assert extraction.read_bytes() == original_extraction
        assert {p: p.read_bytes() for p in (tmp_path / "wiki").rglob("*.md")} == wiki_md
        delete_source(config, sid)
        assert client.get(url).status_code == 404 and not path.exists()
    assert not drained


def test_real_docling_native_optional(tmp_path):
    if adapter.docling_version() is None:
        pytest.skip("install the docling extra to exercise local PDF conversion")
    path = tmp_path / "fixture.pdf"
    sid = make_layout_pdf(path)
    native = parse_document(path)
    items = adapter.convert_pdf(path.read_bytes())
    overlay = adapter.aligned_structure(items, native, sid, adapter.docling_version(), "native")
    assert overlay["counts"]["located"] >= 9
    pages = {page.number: page.text for page in native.pages}
    located = set()
    for entry in items:
        if entry["alignment"] == "located":
            span = pages[entry["page_number"]][entry["char_start"]:entry["char_end"]]
            assert " ".join(span.split()) == " ".join(entry["text"].split())
            located.add(entry["text"])
    assert {"Left first", "Right second", "Method", "92.5%", "z = x + y"} <= located
