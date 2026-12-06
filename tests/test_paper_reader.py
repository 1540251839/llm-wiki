"""Paper Wiki reader: one page identity, model-free state, verified excerpts."""
from __future__ import annotations

import hashlib
import mimetypes
import shutil
import subprocess
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient

from researchwiki.app import ingest
from researchwiki.config import load_config
from researchwiki.web.app import create_app


def _pdf(path: Path) -> Path:
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((40, 60), "Reader Test Paper on Rumor Graphs", fontsize=16)
    page.insert_text((40, 100), "Abstract: We study ReaderMarker propagation graphs for rumor detection.")
    document.save(path)
    document.close()
    return path


def _ingest(config, path: Path) -> str:
    assert ingest(config, path, quality_mode="basic")["status"] == "indexed"
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_pdfjs_static_media_types_do_not_depend_on_os(tmp_path, monkeypatch):
    # Reproduce the Windows registry error on every CI OS. The browser
    # must get executable module MIME types even if platform guessing is wrong.
    mimetypes.init()
    monkeypatch.setitem(mimetypes.types_map, ".mjs", "text/plain")
    monkeypatch.setitem(mimetypes.types_map, ".wasm", "application/octet-stream")
    assert mimetypes.guess_type("pdf.min.mjs")[0] == "text/plain"
    assets = {
        "vendor/pdfjs/pdf.min.mjs": "text/javascript",
        "vendor/pdfjs/pdf.worker.min.mjs": "text/javascript",
        "vendor/pdfjs/wasm/openjpeg.wasm": "application/wasm",
        "paper-reader.js": "text/javascript",
        "workbench.css": "text/css",
    }
    with TestClient(create_app(tmp_path)) as client:
        for path, expected in assets.items():
            url = "/assets/" + path
            response = client.get(url)
            assert response.status_code == 200 and len(response.content) > 100
            assert response.headers["content-type"].split(";")[0] == expected
            assert response.headers["x-content-type-options"] == "nosniff"
            head = client.head(url)
            assert head.status_code == 200 and not head.content
            assert head.headers["content-type"].split(";")[0] == expected
            assert head.headers["x-content-type-options"] == "nosniff"
            assert client.get(url, headers={"If-None-Match": response.headers["etag"]}).status_code == 304
        assert client.get("/assets/vendor/pdfjs/not-installed.mjs").status_code == 404


def test_reading_state_follows_identity_depth_and_original(tmp_path, monkeypatch):
    def no_model(*args, **kwargs):
        raise AssertionError("the reader must not call a model")
    monkeypatch.setattr("researchwiki.llm.client.LLMClient.generate", no_model)
    config = load_config(tmp_path)
    pdf_id = _ingest(config, _pdf(tmp_path / "reader.pdf"))
    note = tmp_path / "reader.md"
    note.write_text("# Markdown Reader Paper\n\nAbstract: ReaderMarker in plain text.\n", encoding="utf-8")
    md_id = _ingest(config, note)
    with TestClient(create_app(tmp_path)) as client:
        state = client.get(f"/api/documents/{pdf_id}/reading").json()
        assert state["original"] == "verified" and state["file_type"] == "pdf"
        assert state["extraction_mode"] == "basic" and state["deep_read"] is False
        assert state["paper_page"]["stable_id"] == "paper:" + pdf_id
        assert state["file_url"] == f"/api/documents/{pdf_id}/file?inline=true"
        listed = {item["id"]: item for item in client.get("/api/documents").json()["items"]}
        assert listed[pdf_id]["paper_page_id"] == state["paper_page"]["id"]
        by_identity = client.get("/api/wiki/pages", params={"stable_id": "paper:" + pdf_id}).json()["items"]
        assert [page["id"] for page in by_identity] == [state["paper_page"]["id"]]

        markdown = client.get(f"/api/documents/{md_id}/reading").json()
        assert markdown["file_type"] == "md" and markdown["original"] == "verified"

        raw = Path(client.app.state.config.root / "raw" / "papers" / (pdf_id + ".pdf"))
        original = raw.read_bytes()
        raw.write_bytes(original + b"\n%changed")
        changed = client.get(f"/api/documents/{pdf_id}/reading").json()
        assert changed["original"] == "changed" and changed["file_url"] == ""
        raw.unlink()
        assert client.get(f"/api/documents/{pdf_id}/reading").json()["original"] == "missing"
        assert client.get("/api/documents/not-a-hash/reading").status_code == 404


def test_excerpt_note_is_verified_linked_and_kept_out_of_the_wiki(tmp_path):
    config = load_config(tmp_path)
    sid = _ingest(config, _pdf(tmp_path / "reader.pdf"))
    with TestClient(create_app(tmp_path)) as client:
        state = client.get(f"/api/documents/{sid}/reading").json()
        page = state["paper_page"]
        wiki = client.get(f"/api/wiki/pages/{page['id']}").json()
        wiki_file = client.app.state.config.root / wiki["path"]
        before = wiki_file.read_bytes()
        evidence = client.get(f"/api/documents/{sid}/evidence", params={"page": 1, "start": 0, "end": 0}).json()
        start = evidence["text"].index("ReaderMarker")
        quote = evidence["text"][start:start + len("ReaderMarker propagation graphs")]
        ref = {"source_id": sid, "page_number": 1, "char_start": evidence["char_start"] + start,
               "char_end": evidence["char_start"] + start + len(quote), "parser_id": evidence["parser_id"],
               "parser_version": evidence["parser_version"], "evidence_text": quote}
        payload = {"origin": "human", "note_kind": "literature_fact", "title": "Excerpt",
                   "content": quote + " [3]", "wiki_page_keys": [page["stable_id"]],
                   "citations": [{"citation_index": 3, "provenance": [ref]}]}
        tampered = {**payload, "citations": [{"citation_index": 3, "provenance": [{**ref, "evidence_text": "invented"}]}]}
        assert client.post("/api/research-notes", json=tampered).status_code == 422
        saved = client.post("/api/research-notes", json=payload)
        assert saved.status_code == 201, saved.text
        refs = saved.json()["evidence_refs"]
        assert [(r["char_start"], r["char_end"], r["evidence_text"]) for r in refs] == [(ref["char_start"], ref["char_end"], quote)]
        linked = client.get(f"/api/wiki/pages/{page['id']}/research-notes").json()
        assert linked["stable_id"] == "paper:" + sid and linked["total"] == 1
        assert wiki_file.read_bytes() == before


def test_paper_tabs_place_every_heading_once():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for frontend behavior tests")
    script = r"""
const assert = require("node:assert/strict");
const asset = require("node:fs").readFileSync(process.argv[1], "utf8");
const source = asset.slice(asset.indexOf("function renderWikiReading("), asset.indexOf("function sourceFileURL("));
const tabs = new Function("renderMarkdown", "escapeHTML", source + ";return renderPaperTabs")(s => s, s => s);
const doc = ["---", "id: paper:x", "---", "# Title", "## 基本信息", "authors", "## 核心概述", "overview [1]",
  "## 方法原理", "method [2]", "## 关键发现", "finding [3]", "## 局限与适用范围", "limit [4]",
  "## 更多已核对知识", "### 方法原理", "more method [5]", "### 局限与适用范围", "more limit [6]",
  "## 实验信息", "setup", "## 已核验事实", "### 方法", "fact method [7]", "### 实验结论", "fact result [8]",
  "### 研究问题", "fact question [9]", "## 关联知识", "nav", "## 方法", "- [[Bi-GCN]]",
  "## 自定义历史栏目", "legacy text", "## 来源证据", "evidence", "## 我的笔记", "my note"].join("\n");
const html = tabs(doc, "standard");
const where = text => Object.keys(html).filter(key => html[key].includes(text));
for (const [text, tab] of [["authors","overview"],["overview [1]","overview"],["method [2]","method"],
  ["finding [3]","experiment"],["limit [4]","limitation"],["more method [5]","method"],["more limit [6]","limitation"],
  ["setup","experiment"],["fact method [7]","method"],["fact result [8]","experiment"],["fact question [9]","overview"],
  ["[[Bi-GCN]]","overview"],["legacy text","overview"],["evidence","overview"],["my note","notes"]]) {
  assert.deepEqual(where(text), [tab], text);
}
assert.equal(tabs("plain text without headings").overview.includes("plain text"), true);
"""
    asset = Path(__file__).resolve().parents[1] / "researchwiki/web/static/app.js"
    subprocess.run([node, "-e", script, str(asset)], check=True)


def test_precise_highlight_uses_offsets_for_repeated_text(tmp_path):
    path = tmp_path / "repeat.pdf"
    with pymupdf.open() as pdf:
        p = pdf.new_page(width=400, height=500)
        p.insert_text((40, 60), "A Paper on Graphs")
        p.insert_text((40, 100), "Repeated evidence phrase.")
        p.insert_text((40, 300), "Repeated evidence phrase.")
        pdf.save(path)
    cfg = load_config(tmp_path)
    sid = _ingest(cfg, path)
    with TestClient(create_app(tmp_path)) as client:
        endpoint = f"/api/documents/{sid}/evidence"
        whole = client.get(endpoint, params={"page": 1}).json()
        phrase = "Repeated evidence"
        first = whole["text"].index(phrase)
        second = whole["text"].rindex(phrase)
        def locate(start):
            response = client.get(endpoint, params={"page": 1, "start": start,
                "end": start + len(phrase), "highlight": True,
                "parser_id": whole["parser_id"], "parser_version": whole["parser_version"]})
            assert response.status_code == 200, response.text
            data = response.json()
            assert data["text"] == phrase and data["source_hash_verified"]
            assert data["highlight"]["granularity"] == "text"
            return data["highlight"]["rects"][0]
        a, b = locate(first), locate(second)
        assert a[1] < b[1] and all(0 <= value <= 1 for value in a + b)


def test_pdf_location_unknown_parser_and_rotation(tmp_path):
    from researchwiki.parsing.pdf import parse_file
    from researchwiki.parsing.pdf_locator import locate_pdf_span
    path = tmp_path / "rotated.pdf"
    with pymupdf.open() as pdf:
        p = pdf.new_page(width=400, height=500)
        p.insert_text((45, 80), "Rotation marker.")
        p.set_rotation(90)
        pdf.save(path)
    document = parse_file(path)
    text = document.pages[0].text
    start = text.index("Rotation")
    located = locate_pdf_span(path.read_bytes(), document, 1, start, start + 8)
    assert located["granularity"] == "text"
    x0, y0, x1, y1 = located["rects"][0]
    assert 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1
    assert x0 > 0.7 and y0 < 0.3
    document.parser_id = "unsupported"
    assert locate_pdf_span(path.read_bytes(), document, 1, start, start + 8)["rects"] == []
