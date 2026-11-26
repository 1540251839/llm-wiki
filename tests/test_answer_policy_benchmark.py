import pytest

from benchmarks.answer_policies import Originals, draft_checks, fingerprint, refusal_controls
from benchmarks.answer_policy_grading import grade_payload, summarize, validate


def test_replay_checks_the_original_range_and_parser(tmp_path):
    sources = Originals(tmp_path)
    sid = "a" * 64
    sources.documents[sid] = ("sample", "pymupdf", "1", {2: "xpublictext"})
    span = {
        "source_id": sid,
        "char_start": 1,
        "char_end": 7,
        "page_number": 2,
        "parser_id": "pymupdf",
        "parser_version": "1",
        "evidence_text": "public",
        "source_hash_verified": True,
    }
    assert sources.matches(span)
    for override in (
        {"parser_version": "2"},
        {"evidence_text": "publix"},
        {"page_number": 3},
        {"char_end": 9},
        {"source_hash_verified": False},
    ):
        assert not sources.matches({**span, **override})


def test_structured_draft_checks_are_assigned_to_the_original_statement_id():
    draft = ('{"kind":"general_knowledge","text":"注意力可用于序列建模。","evidence_ids":[]}\n'
             '{"kind":"source_fact","text":"The study reports an accuracy of 94%.","evidence_ids":[9]}')
    checks = draft_checks(draft, [], "B3")
    assert len(checks) == 1
    assert checks[0]["statement_id"] == 2 and checks[0]["citation_indices"] == [9]
    assert not checks[0]["citation_exists"]


def test_blind_judge_only_uses_numbered_source_objects_and_body():
    case = {
        "question": "方法？",
        "rubric": "看原文",
        "rows": [{"retrieval_key": "s1"}, {"retrieval_key": "s2"}],
    }
    sources = [{"citation_index": 1, "title": "P", "provenance": [{"evidence_text": "exact"}]}]
    trial = {
        "group": "B3",
        "rows_used": ["s1"],
        "context_sources": sources,
        "calls": [],
        "result": {"answer": "正文 [1]\n\nSources\n\n[2] ignored", "sources": []},
    }
    payload = grade_payload(case, trial)
    assert "group" not in payload
    assert "ignored" not in payload["answer"]
    assert payload["citation_sources"] == {1: {"title": "P", "text": ["exact"]}}


def test_refusal_controls_keep_the_empty_pool_and_scope_explicit():
    original = {"retrieval_key": "verified-abstract"}
    controls = refusal_controls(
        {"cases": [{"id": "bigcn", "scope": ["paper"], "oracle_rows": [original]}]}
    )["cases"]
    assert all(c["scope"] == ["paper"] for c in controls)
    assert controls[0]["candidate_sha256"] == fingerprint([])
    assert controls[1]["candidate_sha256"] == fingerprint([original])


def test_grading_ratios_use_actual_denominators_and_missing_stream_usage():
    score = dict(
        correctness=1,
        relevance=2,
        completeness=1,
        readability=2,
        paper_facts=1,
        unsupported_facts=0,
        cited_units=2,
        entailed_units=1,
        evidence_gap_expected=False,
        correct_abstention=False,
        needless_fallback=False,
        rationale="判断",
    )
    validate(score)
    with pytest.raises(ValueError):
        validate({**score, "entailed_units": 3})
    with pytest.raises(ValueError):
        validate({**score, "correct_abstention": True})
    trial = {
        "calls": [{"usage": None}, {"usage": {"total_tokens": 42}}],
        "requests": 3,
        "resolved": {"1": True},
        "seconds": 1.5,
        "result": {"mode": "partial_answer"},
    }
    stats = summarize([(trial, score)])
    assert (stats["cited_units"], stats["entailed_units"]) == (2, 1)
    assert (stats["calls"], stats["requests"], stats["usage_reports"], stats["reported_tokens"]) == (
        2,
        3,
        1,
        42,
    )
