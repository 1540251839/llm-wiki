"""Table comparisons select explicit cells and retain the physical origin of each condition."""
import hashlib
import json

import pymupdf as pdf
import pytest
from fastapi.testclient import TestClient

from researchwiki.app import ingest
from researchwiki.config import load_config
from researchwiki.extraction.experiments import _checksum, cache_path
from researchwiki.qa.experiment_qa import experiment_answer, is_experiment_question
from researchwiki.qa.engine import answer_events
from researchwiki.web import create_app
from test_qa_citation_repair import ScriptedModel, evidence, repairs


def _paper(root, title, score, split, *, condition_text=None, note=None):
    path = root / (title + ".pdf")
    with pdf.open() as doc:
        page = doc.new_page(width=900, height=380)
        page.insert_text((30, 34), title, fontsize=18)
        page.insert_text((30, 54), "Jane Brown and Alex Chen")
        page.insert_text((30, 78), "Abstract: We report the performance of two systems for rumor detection.")
        caption = ("Table 1. Main results; Dataset: Weibo; Version: v2; Task: rumor; Split: " + split +
                   "; Protocol: frozen" + ("" if condition_text else "; Backbone: BERT; Aggregation: seed mean; Seeds: 3"))
        page.insert_text((30, 115), caption, fontsize=8)
        xs = [30, 140, 225, 310]
        ys = [124, 147, 170, 193]
        for x in xs:
            page.draw_line((x, ys[0]), (x, ys[-1]))
        for y in ys:
            page.draw_line((xs[0], y), (xs[-1], y))
        for i, row in enumerate([["Method", "Accuracy (%)", "Macro-F1 (%)"],
                                 ["Baseline", "70", "58"], ["Model-A", score, "65"]]):
            for j, label in enumerate(row):
                page.insert_text((xs[j] + 4, ys[i] + 16), label, fontsize=9)
        page.insert_text((30, 212), note or "Note: all measurements use held-out scores.", fontsize=9)
        if condition_text:
            other = doc.new_page()
            for i, text in enumerate(condition_text):
                other.insert_text((30, 30 + 30*i), text, fontsize=9)
        doc.save(path)
    sid = hashlib.sha256(path.read_bytes()).hexdigest()
    ingest(load_config(root), path, quality_mode="basic")
    return sid


@pytest.fixture()
def library(tmp_path):
    config = load_config(tmp_path)
    return config, [_paper(tmp_path, "Filtering Outcomes in Weibo", "82", "random"),
                    _paper(tmp_path, "Reweighted Inputs in Weibo", "84", "random")]


def test_qa_picks_matching_row_instead_of_first_and_traces_fields(library):
    config, ids = library
    result = experiment_answer(config, "比较两篇论文在 Weibo 上 Model-A 的 Accuracy。", source_ids=ids)
    assert result["mode"] == "experiment_comparison" and result["citations"]["used"] == [1, 2]
    report = result["experiment_comparison"]
    assert report["ranking"] == [ids[1], ids[0]]
    assert report["comparisons"][0]["status"] == "strict"
    assert "82%" in result["answer"] and "84%" in result["answer"] and "70%" not in result["answer"]
    for src, expected_value in zip(result["sources"], ("82", "84")):
        ref = src["provenance"][0]
        assert ref["fields"]["value"][0]["quote"] == expected_value
        assert ref["fields"]["method_name"][-1]["row"] == ref["row"]
        assert ref["fields"]["method_name"][-1]["column"] != ref["column"]
        assert ref["fields"]["metric"][0]["row"] != ref["row"]
        assert ref["fields"]["dataset"][0]["kind"] == "caption"
    assert result["checks"][-1]["citation_indices"] == [1, 2]


def test_ambiguous_question_can_be_resolved_by_user_cell_ids(library):
    config, ids = library
    question = "比较两篇论文的实验结果"
    first = experiment_answer(config, question, source_ids=ids)
    assert first["mode"] == "clarification" and first["reason"] == "ambiguous_experiments"
    report = first["experiment_comparison"]
    assert report["candidate_counts"] == {sid: 4 for sid in ids} and report["selected"] == {}
    choice = {sid: next(r["experiment_id"] for r in report["candidates"][sid] if
                        r["metric"] == metric and r["method_name"] == "Model-A")
              for sid, metric in zip(ids, ("accuracy", "macro-F1"))}
    second = experiment_answer(config, question, source_ids=ids, experiment_ids=choice)
    text_choice = experiment_answer(config, question + " " + " ".join(choice.values()), source_ids=ids)
    assert second["experiment_comparison"] == text_choice["experiment_comparison"]
    assert second["experiment_comparison"]["selected"] == choice
    assert second["experiment_comparison"]["comparisons"][0]["status"] == "incomparable"
    assert second["experiment_comparison"]["ranking"] == [] and "排名" not in second["answer"]
    crossed = {ids[0]: choice[ids[1]], ids[1]: choice[ids[0]]}
    assert experiment_answer(config, question, source_ids=ids, experiment_ids=crossed)["mode"] == "clarification"


def test_different_splits_and_unknown_metric_fields(library, tmp_path):
    config, (first, _) = library
    other = _paper(tmp_path, "Event Split Research", "90", "event")
    answer = experiment_answer(config, "比较两篇论文中 Model-A 的 Macro-F1", source_ids=[first, other])
    pair = answer["experiment_comparison"]["comparisons"][0]
    assert pair["status"] == "incomparable" and "split" in pair["different"]
    assert answer["experiment_comparison"]["ranking"] == []
    unknown = experiment_answer(config, "比较两篇论文在 PHEME 上 Model-A 的 AUROC", source_ids=[first, other])
    assert unknown["mode"] == "no_evidence" and not unknown["citations"]["used"]


def test_scope_and_source_integrity(library):
    config, ids = library
    assert not is_experiment_question("比较这两篇论文的模型设计")
    assert experiment_answer(config, "比较这两篇论文的模型设计", source_ids=ids) is None
    question = "Compare accuracy in Filtering Outcomes in Weibo and Reweighted Inputs in Weibo for Model-A."
    assert experiment_answer(config, question)["mode"] == "experiment_comparison"
    assert experiment_answer(config, question, source_ids=[])["mode"] == "clarification"
    bad = config.root / "raw" / "papers"
    next(bad.glob("*.pdf")).write_bytes(b"changed")
    assert experiment_answer(config, question, source_ids=ids)["reason"] == "invalid_experiment_source"


def test_joint_citation_repair_covers_each_clause_and_rejects_unsupported_suffix():
    left = "The first model filters ambiguous inputs"
    right = "The second model reweights uncertain examples"
    sentence = f"{left}, whereas {right}"
    rows = [evidence(1, left + "."), evidence(2, right + ".")]
    response = repairs({"statement_id": 1, "supports_statement": True, "sources": [
        {"part": left, "source": 1, "quote": left + "."},
        {"part": right, "source": 2, "quote": right + "."},
    ]})
    for draft in (sentence, sentence + ", proving that both models always work"):
        model = ScriptedModel(draft + ".", response)
        result = list(answer_events("Compare the methods used to handle noise.", rows, model))[-1]["data"]
        if draft == sentence:
            assert result["mode"] == "llm"
            assert result["checks"][0]["citation_indices"] == [1, 2]
            assert len(result["checks"][0]["citation_attribution"]["components"]) == 2
        else:
            assert result["mode"] == "local_evidence" or result["mode"] == "no_evidence"
            assert result["citation_repair"]["status"] == "failed"


def test_requirement_hint_uses_final_packed_objects():
    row = evidence(1, "The model removes ambiguous training examples.")
    model = ScriptedModel("The model removes ambiguous training examples [1].")
    needs = [{"need": "method", "source_id": "1"*64, "status": "direct", "evidence_keys": ["raw:1"]},
             {"need": "cause", "source_id": "1"*64, "status": "direct", "evidence_keys": ["raw:not-packed"]}]
    result = list(answer_events("What did this study report?", [row], model, {"evidence_needs": needs}))[-1]["data"]
    prompt = model.prompts[0][1]
    assert "/method=D" in prompt and "/cause=M" in prompt
    assert result["context"]["prompt_overhead_chars"] > len(prompt.split("ResearchWiki evidence")[0])
    assert [v["status"] for v in result["evidence_needs"]] == ["direct", "missing"]


def test_numeric_hint_and_trace_downgrade_an_over_budget_span():
    text = "This paper introduces a benchmark. " * 100 + "The benchmark defines 23 categories."
    row = evidence(1, text)
    model = ScriptedModel("The supplied evidence does not establish the number of categories.")
    need = {"need": "count_classes", "status": "direct", "evidence_keys": ["raw:1"], "source_id": None}
    events = list(answer_events("这个基准的类别数是多少？", [row], model,
                                {"max_page_chars": 1000, "evidence_needs": [need]}))
    prompt = model.prompts[0][1]
    assert "23 categories" not in prompt and "count_classes=M" in prompt and "计数单位" in prompt
    assert events[-1]["data"]["evidence_needs"] == [{**need, "status": "missing", "evidence_keys": []}]


def test_first_use_parses_tables_and_recovers_stale_cached_values(library):
    config, ids = library
    cache_path(config.root, ids[0]).unlink()
    cached = cache_path(config.root, ids[1])
    wrapper = json.loads(cached.read_bytes())
    payload = wrapper["payload"]
    for rec in payload["records"]:
        rec["value"] = 999
    for table in payload["tables"]:
        table.pop("condition_text", None)
    cached.write_text(json.dumps({"payload": payload, "digest": _checksum(payload)}))
    question = "比较两篇论文在 Weibo 上 Model-A 的 Accuracy。"
    with TestClient(create_app(config.root)) as client:
        result = client.post("/api/ask", json={"question": question, "source_ids": ids}).json()
        assert result["mode"] == "experiment_comparison" and "999" not in result["answer"]
        assert cache_path(config.root, ids[0]).is_file()
        for source in result["sources"]:
            ref = source["provenance"][0]
            assert client.get(ref["evidence_url"]).headers["content-type"] == "image/png"
        assert [r["value"] for r in client.get(f"/api/documents/{ids[1]}/experiments").json()["records"]] == [70, 58, 84, 65]
        sse = client.post("/api/ask/stream", json={"question": question, "source_ids": ids}).text
        assert "event: result" in sse and "experiment_comparison" in sse


def test_condition_recovery_requires_explicit_table_scope_and_no_contradiction(tmp_path):
    config = load_config(tmp_path)
    body = ["For Table 9, Backbone: RoBERTa.", "For Table 1, Backbone: BERT; Seeds: 3."]
    def make(title, lines):
        return _paper(tmp_path, title, "82", "random", condition_text=lines, note="Note: Aggregation: seed mean.")
    a, b = make("Explicit Reference Alpha", body), make("Explicit Reference Beta", body)
    question = "比较 Model-A 的 Accuracy"
    result = experiment_answer(config, question, source_ids=[a, b])
    assert result["experiment_comparison"]["comparisons"][0]["status"] == "strict"
    fields = result["sources"][0]["provenance"][0]["fields"]
    assert fields["aggregation"][0]["kind"] == "footnote"
    assert fields["backbone"][0]["kind"] == "text" and fields["backbone"][0]["page"] == 2
    assert fields["backbone"][0]["bbox"] and "For Table 1," in fields["backbone"][0]["quote"]
    c = make("Conflicting Reference Gamma", body + ["For Table 1, Backbone: DistilBERT."])
    result = experiment_answer(config, question, source_ids=[a, c])
    assert "backbone" in result["experiment_comparison"]["comparisons"][0]["missing"]
    assert not result["experiment_comparison"]["ranking"]
