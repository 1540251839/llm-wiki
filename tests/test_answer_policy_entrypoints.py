"""User-facing answer policies remain independent of the selected retrieval channel."""
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from researchwiki import app, cli
from researchwiki.config import load_config
from researchwiki.web.app import create_app


class AcademicModel:
    enabled, provider, model = True, "fixture", "academic"
    calls = 0

    def __init__(self, options):
        pass

    def stream_generate(self, system, question, **kwargs):
        type(self).calls += 1
        yield "注意力机制通过计算权重聚合不同位置的信息。"


def test_rest_sse_and_note_use_policy_and_separate_sources(tmp_path, monkeypatch):
    AcademicModel.calls = 0
    monkeypatch.setattr(app, "LLMClient", AcademicModel)
    with TestClient(create_app(tmp_path)) as client:
        assert client.get("/api/health").json()["qa"]["answer_policy"] == "augmented"
        payload = {"question": "什么是 Transformer？", "evidence_scope": "raw"}
        first = client.post("/api/ask", json=payload).json()
        assert (first["answer_policy"], first["mode"], first["sources"]) == ("augmented", "model_knowledge", [])
        restricted = client.post("/api/ask", json={**payload, "source_ids": []}).json()
        assert restricted["mode"] == "no_evidence"
        stream = client.post("/api/ask/stream", json={**payload, "answer_policy": "grounded"}).text
        final = json.loads(stream.split("event: result\ndata: ")[1].splitlines()[0])
        assert (final["answer_policy"], final["mode"], final["sources"]) == ("grounded", "no_evidence", [])
        assert client.post("/api/ask", json={**payload, "answer_policy": "raw"}).status_code == 422
        assert AcademicModel.calls == 1
        before = client.get("/api/search", params={"q": "注意力机制"}).json()
        note = client.post("/api/research-notes", json={"title": payload["question"], "question": payload["question"],
                           "origin": "ai", "content": first["answer"], "answer": first["answer"], "citations": []})
        assert note.is_success, note.text
        assert not note.json().get("evidence_refs")
        assert client.get("/api/search", params={"q": "注意力机制"}).json() == before


def test_retrieval_error_cannot_start_model_fallback(tmp_path, monkeypatch):
    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("private failure detail")

    def forbidden(*args, **kwargs):
        pytest.fail("A retrieval failure must not start an answer model")

    monkeypatch.setattr(app, "_answer_evidence", broken)
    monkeypatch.setattr(app, "LLMClient", forbidden)
    result = app.do_ask_with_metadata(load_config(tmp_path), "什么是 Transformer？")
    assert result["reason"] == "retrieval_error" and result["sources"] == []
    assert "private failure detail" not in str(result)


def test_followup_keeps_an_explicit_paper_restriction_across_references(tmp_path, monkeypatch):
    AcademicModel.calls = 0
    monkeypatch.setattr(app, "LLMClient", AcademicModel)
    result = app.do_ask_with_metadata(load_config(tmp_path), "它有哪些局限？",
        history=[{"question": "仅根据论文解释 Transformer"}, {"question": "它的应用场景呢？"}])
    assert result["mode"] == "no_evidence"
    assert AcademicModel.calls == 0


def test_cli_forwards_policy_independently_of_evidence_scope(tmp_path, monkeypatch, capsys):
    calls = []
    def capture(config, question, top_k, **options):
        calls.append(options)
        return "ok"

    monkeypatch.setattr(cli, "do_ask", capture)
    cli.main(["--root", str(tmp_path), "ask", "什么是 Transformer？", "--answer-policy", "grounded", "--evidence-scope", "raw"])
    assert calls == [{"answer_policy": "grounded", "evidence_scope": "raw"}]
    assert capsys.readouterr().out.strip() == "ok"


@pytest.mark.parametrize("strategy,variant,wiki_navigation", [
    ("A0", "B4", False), ("A0", "B5", False),
    ("A2", "B4", False), ("A2", "B5", True),
])
def test_optional_refiner_is_reached_by_the_normal_answer_endpoint(tmp_path, strategy, variant, wiki_navigation):
    cfg = load_config(tmp_path)
    source = tmp_path / "rumor-method.md"
    source.write_text("# RumorNet: a method for rumor detection\n\n## Approach\n\n"
                      "RumorNet uses a recurrent neural network to model the temporal sequence of rumor posts.\n",
                      encoding="utf-8")
    app.ingest(cfg, source, quality_mode="basic")
    with TestClient(create_app(tmp_path)) as client:
        config = client.app.state.config
        config.qa["augmented_variant"] = variant
        config.retrieval["evidence_strategy"] = strategy
        config.llm["api_key"] = ""
        config.retrieval["query_rewrite"] = False
        result = client.post("/api/ask", json={"question": "RumorNet 有什么方法？"}).json()
        stages = {r["stage"]: r for r in result["retrieval_trace"]}
        assert stages["evidence_refinement"]["selected"] > 0
        assert stages["evidence_refinement"]["extra_model_calls"] == 0
        assert ("wiki_navigation" in stages) is wiki_navigation
        assert result["mode"] == "local_evidence"
