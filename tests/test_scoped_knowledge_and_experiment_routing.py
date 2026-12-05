"""Cross-module identity and descriptive/numeric question boundary."""
import copy
import json
from types import SimpleNamespace

import pytest

from researchwiki.app import do_answer_events, ingest
from researchwiki.compilation import CompilationService
from researchwiki.config import load_config
from researchwiki.extraction.document_knowledge import page_entity_spellings
from researchwiki.qa.experiment_qa import is_experiment_question
from researchwiki.research.routing import research_route
from researchwiki.wiki import refine
from researchwiki.wiki.entity_candidates import entity_inventory


@pytest.mark.parametrize("question", [
    "比较所选两篇论文对情感树库的实验协议：标签是从什么粒度得到的，训练和测试各使用哪些粒度，五分类与二分类怎样处理中性？区分句子与短语的指标能否直接比较。",
    "比较两篇论文的实验条件和数据划分。",
    "Compare the training and testing protocols and evaluation metrics in these papers.",
])
def test_protocol_questions_are_not_numeric_cell_selection(question):
    assert not is_experiment_question(question)
    assert research_route(question, source_ids=["a", "b"])[1] != "experiment"
    assert is_experiment_question(question, {"a": "explicit-cell"})


@pytest.mark.parametrize("question", [
    "比较两篇论文的实验结果",
    "比较 Model-A 的 Accuracy",
    "比较两篇论文不同数据划分下的准确率分别是多少",
    "Compare accuracy in Paper A and Paper B.",
])
def test_measurement_questions_keep_table_route(question):
    assert is_experiment_question(question)


def test_empty_table_fallback_keeps_resolved_scope_and_raw_evidence(tmp_path, monkeypatch):
    cfg = load_config(tmp_path)
    a, b, c = [letter * 64 for letter in "abc"]
    observed = []
    def table(*args, **kwargs):
        return {"reason": "no_matching_experiments", "mode": "no_evidence", "answer": "table miss",
                "sources": [], "experiment_comparison": {"candidate_counts": {a: 0, b: 0}}}
    def retrieve(config, question, top_k, scope, on_stage, **kwargs):
        observed.append((scope, kwargs.get("source_ids")))
        return []
    def answer(question, results, llm, context_config):
        assert context_config["source_restricted"]
        assert context_config["sufficiency_source_ids"] == [a, b]
        yield {"event": "result", "data": {"mode": "no_evidence", "answer": "raw path", "sources": []}}
    monkeypatch.setattr("researchwiki.qa.experiment_qa.experiment_answer", table)
    monkeypatch.setattr("researchwiki.app._answer_evidence", retrieve)
    monkeypatch.setattr("researchwiki.app.answer_events", answer)
    question = "比较两篇论文的实验结果"
    result = list(do_answer_events(cfg, question, source_ids=[a, b, c], answer_policy="grounded"))[-1]["data"]
    assert observed == [("raw", [a, b])]
    assert result["answer"] == "raw path"
    assert any(s.get("status") == "fallback" for s in result["retrieval_trace"])
    result = list(do_answer_events(cfg, question, source_ids=[a, b], experiment_ids={a: "cell"},
                                   answer_policy="grounded"))[-1]["data"]
    assert result["answer"] == "table miss" and len(observed) == 1


def test_aliases_reach_refinement_experiments_and_governance_without_leaking(tmp_path, monkeypatch):
    cfg = load_config(tmp_path)
    class Model:
        enabled = True
        def structured(self, system, user):
            return {"title": "A Graph Study", "methodology": "Graph encoding",
                    "methods": [{"name": "Graph Neural Network"}, {"name": "GNN"}],
                    "claims": [{"statement": "We use GNN to encode the graph.", "claim_type": "method",
                                "entities": [{"type": "method", "name": "GNN"}],
                                "evidence": {"quote": "We use GNN to encode the graph."}}],
                    "knowledge_details": [{"kind": "method", "entity": "GNN", "field": "principle",
                        "text": "Graph encoder", "quote": "GNN propagates messages along graph edges."}]}
    path = tmp_path / "graph.txt"
    path.write_text("A Graph Study\n\nAbstract: We study graph encoding.\n\n"
                    "3 Method\n\nGraph Neural Network (GNN).\n\n"
                    "We use GNN to encode the graph.\n\nGNN propagates messages along graph edges.",
                    encoding="utf-8")
    assert ingest(cfg, path, quality_mode="standard", llm_client=Model())["status"] == "indexed"
    service = CompilationService(cfg)
    key = next(p["id"] for p in service.manifest()["pages"] if p["title"] == "Graph Neural Network")
    spec = service._knowledge_spec(key)
    src = spec["contributors"][0][0]
    assert "GNN" in page_entity_spellings(spec, src.source_id)
    assert "GNN" not in page_entity_spellings(spec, "another-paper")
    assert "GNN" not in spec["aliases"]
    refs, _ = refine._source_material(src, [], spec)
    assert any("GNN propagates messages" in r["evidence_text"] for r in refs)
    before = refine.identity(cfg, spec)
    without = {k: v for k, v in spec.items() if k != "source_spellings"}
    assert refine.identity(cfg, without) != before
    monkeypatch.setattr(refine, "read_cache", lambda *args: {"records": [
        {"method_name": "GNN", "value": 1}, {"method_name": "GNN-2", "value": 2}]})
    payload, _ = refine.material(cfg, spec)
    assert [r["value"] for r in payload["guides"][0]["hints"]["experiments"]] == [1]
    inventory = next(e for e in entity_inventory(cfg) if e["canonical_id"] == key)
    assert "GNN" in inventory["source_spellings"][src.source_id]
    assert "GNN" not in inventory["aliases"]
