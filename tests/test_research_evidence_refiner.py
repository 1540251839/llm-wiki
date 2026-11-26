import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from researchwiki.qa.evidence_refiner import refine_evidence, wiki_navigation
from researchwiki.qa.query import classify_research_intent, plan_question


@pytest.mark.parametrize(("question", "intent"), [
    ("谣言检测有什么方法？", "research_overview"), ("多模态谣言检测有哪些技术路线？", "research_overview"),
    ("什么是 Transformer？", "concept_explanation"), ("图神经网络如何用于谣言检测？", "concept_explanation"),
    ("Bi-GCN 论文的核心方法是什么？", "paper_analysis"), ("谣言检测常用哪些数据集？", "knowledge_inventory"),
    ("两篇论文的方法有什么区别？", "literature_comparison"), ("该研究领域还能如何创新？", "research_ideation"),
    ("What accuracy did Bi-GCN achieve on Twitter15?", "experiment_analysis"),
])
def test_research_intent_and_legacy_plan(question, intent):
    assert classify_research_intent(question) == intent
    plan = plan_question(question)
    assert plan["research_intent"] == intent
    assert plan["intent"] in {"paper_question", "literature_comparison"}


def test_optional_facets_use_the_existing_rewrite_call_only():
    model = Mock(enabled=True)
    model.generate.return_value = json.dumps({"query": "compare CNN RNN", "research_intent": "made_up",
                                               "facets": ["优缺点", 2, "X" * 100]})
    plan = plan_question("比较 CNN 与 RNN 的优缺点", model=model)
    model.generate.assert_called_once()
    assert (plan["research_intent"], plan["research_facets"]) == ("literature_comparison", ["优缺点"])
    model.generate.return_value = "bad json"
    assert plan_question("比较两篇论文", model=model)["strategy"] == "rules_fallback"


def row(key, title, quote, sid="p1"):
    source = {"source_id": sid, "source_hash_verified": True, "char_start": 10, "char_end": 10 + len(quote),
              "evidence_text": quote, "page_number": 4, "parser_version": "example-parser-v2"}
    return {"retrieval_key": key, "title": title, "sources": [source], "content": quote,
            "evidence_type": "raw_excerpt", "verification_status": "raw_excerpt"}


def test_field_overview_filters_config_metrics_and_other_domains_preserving_spans():
    rows = [row("1", "Rumor detection", "We use F1 to select hyperparameter values."),
            row("2", "Rumor detection", "Our approach uses an adversarial neural network to extract features."),
            row("3", "Rumor detection", "On Pheme we obtain a p-value of 0.07."),
            row("4", "Hate speech", "We use an adversarial neural network to classify hate speech.")]
    selected, trace = refine_evidence("谣言检测有什么方法？", rows, intent=None)
    assert selected == [rows[1]]
    assert selected[0]["sources"] is rows[1]["sources"]
    assert trace["roles"] == {"direct": 1, "unrelated": 3}
    assert trace["extra_model_calls"] == 0


def test_a_specific_subject_is_required_and_background_can_be_retained():
    rows = [row("1", "Rumor detection", "The Transformer implementation is publicly available."),
            row("2", "Rumor detection", "The RNN architecture encodes the propagation paths.")]
    selected, trace = refine_evidence("什么是 Transformer？", rows, intent="concept_explanation")
    assert selected == [rows[0]]
    assert trace["roles"] == {"background": 1, "unrelated": 1}
    assert not refine_evidence("图神经网络如何用于谣言检测？", rows, intent=None)[0]
    assert not refine_evidence("量子纠缠有哪些方法？", rows, intent=None)[0]


def test_metrics_require_the_named_dataset_method_and_observed_metric_value():
    question = "Bi-GCN 在 Twitter15 上的准确率是多少？"
    rows = [row("1", "Results", "Bi-GCN achieved an accuracy of 90.0% on Twitter16."),
            row("2", "Results", "Bi-GCN considers Twitter15. A comparison is shown in Table 9."),
            row("3", "Results", "Bi-GCN achieved an accuracy of 85.2% on Twitter15."),
            row("4", "Results", "Our GCN achieved an accuracy of 90.0% on Twitter15.")]
    assert refine_evidence(question, rows, intent="experiment_analysis")[0] == [rows[2]]


def test_facts_missing_location_or_review_status_cannot_enter():
    valid = row("1", "Rumor detection", "We use a recurrent neural network to model temporal patterns.")
    unreviewed = {**valid, "retrieval_key": "2", "evidence_type": "supported_claim", "verification_status": "pending"}
    stale = {**valid, "retrieval_key": "3", "sources": [{**valid["sources"][0], "source_hash_verified": False}]}
    short = {**valid, "retrieval_key": "4", "sources": [{**valid["sources"][0], "char_end": 12}]}
    rows = [valid, unreviewed, stale, short, valid]
    assert refine_evidence("谣言检测有什么方法？", rows, intent=None)[0] == [valid]


def test_wiki_guides_candidate_owners_only_and_never_supplies_a_missing_fact(tmp_path):
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    contents = [
        {"type": "topic", "title": "Rumor detection", "sources": ["p1"], "path": "wiki/topic.md"},
        {"type": "method", "title": "BERT", "sources": ["p1"], "path": "wiki/method.md", "claims": ["secret claim"]},
        {"type": "topic", "title": "Removed", "sources": ["p2"], "path": "wiki/removed.md"},
    ]
    (wiki / "manifest.json").write_text(json.dumps({"pages": contents}))
    db = Mock()
    db.list_pages_for_source.return_value = [{"type": p["type"], "path": str(tmp_path / p["path"])} for p in contents]
    cfg = SimpleNamespace(wiki_root=wiki, root=tmp_path)
    rows = [row("1", "A study", "BERT is used to encode token representations."),
            row("2", "A study", "We chose a learning rate of 0.001."),
            row("3", "Out of scope", "We trained an encoder for rumor detection.", "p2")]
    q = "谣言检测有什么方法？"
    assert wiki_navigation(cfg, db, q, rows, evidence_scope="raw")["sources"] == {}
    db.list_pages_for_source.assert_not_called()
    nav = wiki_navigation(cfg, db, q, rows, source_ids=["p1"])
    db.list_pages_for_source.assert_called_once_with("p1")
    assert list(nav["sources"]) == ["p1"] and nav["page_count"] == 2
    assert "secret claim" not in repr(nav) and "Removed" not in repr(nav)
    # The caller has already applied the retrieval scope before this point.
    selected, trace = refine_evidence(q, rows[:2], intent="research_overview", navigation=nav)
    assert selected == [rows[0]]
    assert trace["decisions"][0]["wiki_methods"] == ["BERT"]
    assert not refine_evidence("什么是 Transformer？", rows[:2], intent="concept_explanation", navigation=nav)[0]
