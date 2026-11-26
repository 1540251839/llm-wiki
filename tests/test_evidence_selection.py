import hashlib

from fastapi.testclient import TestClient

from researchwiki.app import ingest
from researchwiki.config import load_config
from researchwiki.qa.evidence_selection import select_evidence
from researchwiki.web import create_app


def evidence(key, owner, text):
    return {"retrieval_key": key, "evidence_type": "raw_excerpt", "content": text, "sources": [{
        "source_id": owner, "evidence_text": text, "source_hash_verified": True,
        "page_number": 1, "char_start": 0, "char_end": len(text)}]}


def test_selector_covers_requested_questions_and_papers_with_original_spans():
    a, b = "a" * 64, "b" * 64
    method = evidence("method", a, "Method: the estimator pools messages.")
    repeated = {**method, "retrieval_key": "copy"}
    limit = evidence("limit", b, "Limitations include noisy annotations.")
    irrelevant = evidence("unrelated", a, "Acknowledgements and license for redistribution.")
    out_of_scope = evidence("elsewhere", "c" * 64, "Method and limitations of the estimator.")
    invalid = evidence("stale", a, "Method and limitations.")
    invalid["sources"][0]["source_hash_verified"] = False
    plan = {"standalone_question": "Compare estimator method and limitations", "target_sections": ["method", "limitations"]}
    source_rows = [out_of_scope, invalid, irrelevant, method, repeated, limit]
    selected, trace = select_evidence(plan, source_rows, 2, [a, b])
    assert [r["retrieval_key"] for r in selected] == ["method", "limit"]
    assert selected[0] is method and selected[1] is limit
    assert trace["covered_sections"] == ["limitations", "method"] and trace["extra_model_calls"] == 0
    assert select_evidence(plan, source_rows, 2, [])[0] == []


def test_http_selection_flag_is_per_request_and_coverage_counts_body_only(tmp_path, monkeypatch):
    config = load_config(tmp_path)
    ids = []
    for name in ("AlphaBench", "BetaBench"):
        path = tmp_path / (name + ".md")
        path.write_text("# Benchmark with " + name + "\n\n## Method\n\nBoth methods use annotated observations.\n", encoding="utf-8")
        ingest(config, path, quality_mode="basic")
        ids.append(hashlib.sha256(path.read_bytes()).hexdigest())
    class Answer:
        provider, model, enabled = "test", "local", True

        def __init__(self, _config):
            pass

        def stream_generate(self, *_args, **_kwargs):
            yield "Both methods use annotated observations [1].\n\nSources\n[1] Paper one\n[2] Paper two"
    monkeypatch.setattr("researchwiki.app.LLMClient", Answer)
    with TestClient(create_app(tmp_path)) as client:
        client.app.state.config.retrieval["query_rewrite"] = False
        request = {"question": "Which methods use annotated observations?", "source_ids": ids, "top_k": 2}
        for enabled in (True, False):
            response = client.post("/api/ask", json={**request, "evidence_selection": enabled})
            assert response.status_code == 200
            result = response.json()
            assert result["mode"] == "llm"
            assert bool([s for s in result["retrieval_trace"] if s["stage"] == "evidence_selection"]) == enabled
            assert all(row["in_context"] for row in result["source_coverage"])
            assert sum(row["cited"] for row in result["source_coverage"]) == 1
            flow = next(s for s in result["retrieval_trace"] if s["stage"] == "evidence_flow")
            assert [r["cited"] for r in flow["items"]] == [True, False]
            assert all(r["locator"].startswith("page:1#chars=") for r in flow["items"])
            assert client.app.state.config.retrieval["evidence_selection"] is False

        def unavailable(*args):
            raise ValueError("unavailable ranking features")

        monkeypatch.setattr("researchwiki.qa.evidence_selection.select_evidence", unavailable)
        result = client.post("/api/ask", json={**request, "evidence_selection": True}).json()
        fallback = next(s for s in result["retrieval_trace"] if s["stage"] == "evidence_selection")
        assert fallback["status"] == "fallback" and result["mode"] == "llm"
        assert {p["source_id"] for s in result["sources"] for p in s["provenance"]} == set(ids)
