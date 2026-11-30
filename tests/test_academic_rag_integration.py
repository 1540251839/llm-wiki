"""Cross-layer contracts: progress, exact bounded context and public evidence."""
import hashlib
import shutil
import subprocess
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from researchwiki import app as service
from researchwiki.config import load_config
from researchwiki.index.database import Database
from researchwiki.qa.context import assemble_context
from researchwiki.web.app import create_app


def span(content, start=0):
    return {"source_id": "a" * 64, "page_number": 1, "char_start": start,
            "char_end": start + len(content), "evidence_text": content, "quote": content,
            "original_name": "paper.txt", "locator": f"page:1#chars={start}-{start + len(content)}",
            "source_hash_verified": True, "verification_status": "raw_excerpt"}


def test_parent_budget_preserves_the_matching_child():
    parent = "Unrelated introduction. " * 90 + "DemoSet contains 85 queries."
    child = "DemoSet contains 85 queries."
    row = {"title": "Paper", "content": parent, "evidence_type": "raw_excerpt", "sources": [span(parent)],
           "matched_child": {"content": child, "sources": [span(child, parent.index(child))]}}
    context, included, stats = assemble_context("DemoSet queries", [row], {"max_page_chars": 1100})
    assert child in context
    assert "Unrelated introduction" not in context
    assert included[0]["context_sources"][0]["char_start"] == parent.index(child)
    assert included[0]["expansion"]["reason"] == "context_budget"
    assert stats["used_chars"] <= stats["page_budget_chars"]


def test_clipped_raw_context_updates_the_displayed_span_and_header():
    content = "Exact research evidence. " * 200
    row = {"title": "Paper", "content": content, "evidence_type": "raw_excerpt", "sources": [span(content, 17)]}
    context, included, _ = assemble_context("research evidence", [row], {"max_page_chars": 1200})
    item = included[0]
    source = item["context_sources"][0]
    assert source["evidence_text"] == item["context_excerpt"]
    assert source["char_end"] == 17 + len(item["context_excerpt"])
    assert source["locator"] in context
    assert row["sources"][0]["char_end"] == 17 + len(content)  # do not mutate retrieval


def test_retrieval_status_is_delivered_before_worker_finishes(tmp_path, monkeypatch):
    config = load_config(tmp_path)
    config.llm["api_key"] = ""
    release = threading.Event()
    request_thread = threading.get_ident()

    def retrieve(_config, _question, _top_k, _scope, on_stage):
        assert threading.get_ident() != request_thread
        on_stage({"stage": "query_understanding", "status": "completed"})
        assert release.wait(5)
        on_stage({"stage": "evidence_validation", "status": "completed", "count": 0})
        return []

    monkeypatch.setattr(service, "_answer_evidence", retrieve)
    stream = service.do_answer_events(config, "DemoSet benchmark")
    try:
        first = next(stream)
        assert first["event"] == "status" and first["data"]["stage"] == "query_understanding"
    finally:
        release.set()
    result = next(event["data"] for event in stream if event["event"] == "result")
    assert [row["stage"] for row in result["retrieval_trace"]] == [
        "query_understanding", "evidence_validation", "evidence_sufficiency"]
    assert result["evidence_sufficiency"]["scope"] == "packed_context"
    assert result["evidence_sufficiency"]["passages"] == 0
    assert result["evidence_sufficiency"]["model_calls"] == 0


def test_offline_http_qa_exposes_stages_and_parser_bound_evidence(tmp_path):
    config = load_config(tmp_path)
    source = tmp_path / "study.md"
    source.write_text("# A Traceable Benchmark Study\n\n## Results\n\nDemoSet contains 85 annotated queries.\n" * 4)
    service.ingest(config, source, quality_mode="basic")
    app = create_app(tmp_path)
    app.state.config.llm["api_key"] = ""
    app.state.config.retrieval["rerank"] = {"enabled": False, "api_key": "PRIVATE_RERANK_VALUE"}
    client = TestClient(app)
    answer = client.post("/api/ask", json={"question": "DemoSet queries"}).json()
    assert answer["mode"] == "local_evidence"
    assert answer["retrieval_trace"]
    assert answer["sources"]
    for source in answer["sources"]:
        assert source["ranking_details"]["score_is_truth_probability"] is False
        for evidence in source["provenance"]:
            response = client.get(evidence["evidence_url"])
            assert response.status_code == 200
            assert response.json()["text"] == evidence["evidence_text"]
            assert response.json()["parser_id"] == "text"
            assert client.get(evidence["evidence_url"] + "&parser_version=obsolete").status_code == 409
    settings = client.get("/api/settings")
    assert "PRIVATE_RERANK_VALUE" not in settings.text
    assert settings.json()["retrieval"]["chunking"]["max_chars"] == 512
    stream = client.post("/api/ask/stream", json={"question": "DemoSet queries"}).text
    assert '"stage": "query_understanding"' in stream
    assert '"stage": "context_assembly"' in stream
    assert "event: result" in stream


def test_build_upgrades_old_source_index_without_a_model(tmp_path, monkeypatch):
    config = load_config(tmp_path)
    source = tmp_path / "study.txt"
    source.write_text("Research study\n\n" + "Evidence uses DemoSet in the evaluation. " * 100)
    service.ingest(config, source, quality_mode="basic")
    source_id = hashlib.sha256(source.read_bytes()).hexdigest()
    db = Database(config.db_path)
    db.conn.execute("DELETE FROM source_chunk_index_state")
    db.conn.commit()
    db.close()
    monkeypatch.setattr(service.LLMClient, "generate", lambda *_a, **_k: pytest.fail("offline rebuild called a model"))
    result = service.rebuild(config)
    assert result["original_sources_backfilled"] == 1
    db = Database(config.db_path)
    try:
        assert db.source_index_current(source_id, config.retrieval["chunking"])
        assert db.conn.execute("SELECT max(length(content)) FROM source_chunks").fetchone()[0] <= 512
    finally:
        db.close()


def test_build_switches_raw_index_parser_but_keeps_wiki_evidence_identity(tmp_path, monkeypatch):
    from researchwiki.models import Page, ParsedDocument
    from researchwiki.parsing import ParserAdapter, register_parser, registry

    monkeypatch.setattr(registry, "_PARSERS", {})
    def custom_layout(path):
        text = path.read_text().removeprefix("HEADER\n")
        return ParsedDocument(text, [Page(1, text)])
    register_parser(ParserAdapter("research-layout", "layout-v1", (".txt",), custom_layout))
    config = load_config(tmp_path)
    config.parser["backend"] = "research-layout"
    original = tmp_path / "paper.txt"
    original.write_text("HEADER\nResearch Study\n\nDemoSet contains 85 annotated queries.")
    service.ingest(config, original, quality_mode="basic")
    source_id = hashlib.sha256(original.read_bytes()).hexdigest()
    assert service.rebuild(config)["original_sources_backfilled"] == 0
    config.parser["backend"] = "auto"
    assert service.rebuild(config)["original_sources_backfilled"] == 1
    assert service.rebuild(config)["original_sources_backfilled"] == 0
    database = Database(config.db_path)
    try:
        assert database.source_index_current(source_id, config.retrieval["chunking"], parser_id="text")
        rows = database.conn.execute("SELECT * FROM page_sources WHERE source_id=?", (source_id,)).fetchall()
        assert rows
        assert {row["parser_id"] for row in rows} == {"research-layout"}
        assert {row["parser_version"] for row in rows} == {"layout-v1"}
    finally:
        database.close()
    client = TestClient(create_app(tmp_path))
    # Older bibliography links omit identity; the extraction selects its
    # historical layout even though the rebuilt raw index now uses auto/text.
    link = f"/api/documents/{source_id}/evidence?page=1&start=0&end=14"
    assert client.get(link).json()["text"] == "Research Study"
    assert client.get(link).json()["parser_id"] == "research-layout"
    assert client.get(link + "&parser_id=text").json()["text"].startswith("HEADER")
    register_parser(ParserAdapter("research-layout", "layout-v2", (".txt",), custom_layout), replace=True)
    assert client.get(link).status_code == 409


def test_ranking_card_escapes_untrusted_signal_and_does_not_claim_truth():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node required for browser helper regression")
    asset = Path(__file__).parents[1] / "researchwiki/web/static/app.js"
    script = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const text = fs.readFileSync(process.argv[1], 'utf8');
const scope = {escapeHTML: value => String(value).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;')};
vm.createContext(scope);
vm.runInContext(text.slice(text.indexOf('const ragStageLabels ='),text.indexOf('function renderAnswer(')),scope);
const html = scope.rankingMarkup({ranking_details:{composite:0.9,rerank_status:'unavailable_fallback'},retrieval_signals:['<img src=x onerror=alert(1)>'],expansion:{kind:'parent'}});
assert(html.includes('不表示结论正确的概率'));
assert(html.includes('已补充所在段落'));
assert(html.includes('模型重排未使用'));
assert(!html.includes('<img'));
assert.equal(scope.rankingMarkup({}), '');
"""
    subprocess.run([node, "-e", script, str(asset)], check=True, capture_output=True, text=True)
