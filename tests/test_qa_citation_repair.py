"""The user-visible answer stream may repair missing citations once, using the same evidence."""
import json

import pytest

from researchwiki.llm.client import StructuredOutputError
from researchwiki.qa.engine import answer_events


QUESTION = "Which model changes did the two studies report?"
FILTER = "The first model filters ambiguous inputs"
WEIGHT = "The second model reweights uncertain examples"
DRAFT = f"{FILTER} [1].\n{WEIGHT}."
WITH_REFS = f"{FILTER} [1].\n{WEIGHT} [2]."


def citation(statement_id, source, quote):
    return {"statement_id": statement_id, "source": source, "quote": quote}


def repairs(*patches):
    return json.dumps({"repairs": list(patches)})


class ScriptedModel:
    provider, model, enabled = "test", "scripted-answers", True

    def __init__(self, *replies):
        self.replies = replies
        self.prompts = []

    def generate(self, system, user, **options):
        self.prompts.append((system, user))
        reply = self.replies[len(self.prompts) - 1]
        if isinstance(reply, Exception):
            raise reply
        return reply

    def stream_generate(self, system, user, **options):
        yield self.generate(system, user, **options)


def evidence(number, text):
    start = 30
    span = {
        "source_id": str(number) * 64, "page_number": number, "char_start": start,
        "char_end": start + len(text), "evidence_text": text, "source_hash_verified": True,
        "locator": f"page:{number}#chars={start}-{start + len(text)}",
    }
    return {
        "title": f"Study {number}", "retrieval_key": f"raw:{number}", "evidence_type": "raw_excerpt",
        "retrieval_signals": ["original_text"], "content": text, "sources": [span],
    }


def replay(*replies):
    papers = [
        evidence(1, FILTER + "."),
        evidence(2, WEIGHT + ". Weibo test accuracy was 91%." + " Additional context." * 70 + " CLIPPED_TAIL."),
        evidence(3, "This excluded paper has a private canary."),
    ]
    model = ScriptedModel(*replies)
    budget = {"top_k": 2, "max_page_chars": 1000, "max_context_chars": 8000, "response_reserve_chars": 2500}
    events = list(answer_events(QUESTION, papers, model, budget))
    assert events[-1]["event"] == "result"
    for system, prompt in model.prompts:
        assert len(system) + len(prompt) <= budget["max_context_chars"] - budget["response_reserve_chars"]
        assert "private canary" not in prompt
        assert "CLIPPED_TAIL" not in prompt
    return model, events, events[-1]["data"]


@pytest.mark.parametrize("reply,expected", [
    (WITH_REFS, "llm"),
    ("现有证据不足以回答这个问题。", "no_evidence"),
    (f"{WEIGHT} [8].", "local_evidence"),
    ("Weibo test accuracy was 95% [2].", "local_evidence"),
    (StructuredOutputError("private timeout details", reason="provider_timeout", retryable=True), "local_evidence"),
])
def test_only_missing_citations_can_trigger_a_repair(reply, expected):
    model, events, result = replay(reply)
    assert len(model.prompts) == 1
    assert result["mode"] == expected
    assert not result.get("citation_repair")
    assert "private timeout details" not in str(events)


@pytest.mark.parametrize(("first", "patches", "issue"), [
    (DRAFT, [citation(2, 2, WEIGHT + ".")], "uncited_statements"),
    (f"{FILTER}.\n{WEIGHT}.\n\nSources\n[1] Study 1\n[2] Study 2",
     [citation(1, 1, FILTER + "."), citation(2, 2, WEIGHT + ".")], "no_inline_citations"),
])
def test_repair_corrects_missing_body_references_and_resets_the_stream(first, patches, issue):
    model, events, result = replay(first, repairs(*patches))
    assert len(model.prompts) == 2
    assert result["mode"] == "llm" and not result["fallback_reason"]
    assert result["citation_repair"]["attempts"] == 1
    assert result["citation_repair"]["status"] == "accepted"
    assert result["citation_repair"]["initial_issue"] == issue
    assert result["citations"] == {"valid": True, "used": [1, 2], "invalid": []}
    assert [row["citation_indices"] for row in result["checks"]] == [[1], [2]]
    assert all(row["source_located"] for row in result["checks"])
    sources, = (ev["data"] for ev in events if ev["event"] == "sources")
    assert result["sources"] == sources["sources"]
    assert result["context"] == sources["context"]
    assert [s["provenance"][0]["source_id"] for s in result["sources"]] == ["1" * 64, "2" * 64]
    reset = next(i for i, ev in enumerate(events) if ev["event"] == "reset")
    assert "".join(ev["data"]["text"] for ev in events[:reset] if ev["event"] == "delta") == first
    assert all(ev["event"] != "result" for ev in events[:reset])
    assert 'statement_id' not in "".join(ev["data"]["text"] for ev in events if ev["event"] == "delta")


@pytest.mark.parametrize(("draft", "unsuccessful", "fallback"), [
    (DRAFT, "{", "missing_citations"),
    (DRAFT, repairs(), "missing_citations"),
    (DRAFT, repairs(citation(2, 99, WEIGHT + ".")), "invalid_citations"),
    (DRAFT, repairs(citation(2, 2, "This quote does not occur in the paper.")), "missing_citations"),
    # Both quotes are authentic, but statement 2 is reported verbatim only by paper 2.
    (DRAFT, repairs(citation(2, 1, FILTER + ".")), "insufficient_support"),
    (DRAFT, repairs(citation(2, 2, "CLIPPED_TAIL.")), "missing_citations"),
    (DRAFT, repairs(citation(1, 2, WEIGHT + "."), citation(2, 2, WEIGHT + ".")), "missing_citations"),
    (DRAFT, repairs(citation(2, 2, WEIGHT + "."), citation(2, 2, WEIGHT + ".")), "missing_citations"),
    (f"{FILTER} [1].\nWeibo test accuracy was 95%.",
     repairs({**citation(2, 2, "Weibo test accuracy was 91%."), "supports_statement": True}), "evidence_conflict"),
    (DRAFT, StructuredOutputError("sensitive model details", reason="provider_unavailable", retryable=True),
     "provider_unavailable"),
])
def test_failed_repair_ends_after_one_attempt_and_final_answer_uses_local_evidence(draft, unsuccessful, fallback):
    model, events, result = replay(draft, unsuccessful)
    assert len(model.prompts) == 2
    assert result["mode"] == "local_evidence" and result["fallback_reason"] == fallback
    assert result["citation_repair"]["attempts"] == 1
    assert result["citation_repair"]["status"] == "failed"
    assert result["citation_repair"]["reason"]
    resets = [ev["data"]["reason"] for ev in events if ev["event"] == "reset"]
    assert resets == ["citation_repair", result["fallback_reason"]]
    assert result["citations"]["valid"]
    assert "95%" not in result["answer"] and "[99]" not in result["answer"]
    assert "sensitive model details" not in str(events)


def test_missing_body_number_without_a_located_original_cannot_trigger_repair():
    candidate = evidence(1, FILTER + ".")
    candidate["sources"][0]["source_hash_verified"] = False
    model = ScriptedModel(FILTER + ".")
    result = list(answer_events(QUESTION, [candidate], model))[-1]["data"]
    assert len(model.prompts) == 1 and result["mode"] != "llm"
    assert not result.get("citation_repair")


def test_generate_only_model_supports_the_same_one_attempt_repair():
    model = ScriptedModel(FILTER + ".", repairs(citation(1, 1, FILTER + ".")))
    model.stream_generate = None
    result = list(answer_events(QUESTION, [evidence(1, FILTER + ".")], model))[-1]["data"]
    assert len(model.prompts) == 2 and result["mode"] == "llm"
    assert result["citation_repair"]["status"] == "accepted"
    assert result["checks"][0]["citation_indices"] == [1]


@pytest.mark.parametrize("quote,accepted", [(WEIGHT + ".", True), ("The article describes a separate protocol.", False)])
def test_supported_wiki_claim_can_supply_only_original_text_visible_in_the_first_request(quote, accepted):
    clipped = "The article describes a separate protocol."
    original = WEIGHT + ". " + "Additional context. " * 60 + clipped
    item = evidence(1, original)
    item.update(evidence_type="supported_claim", verification_status="supported", content="模型为不确定样本重新加权。")
    patch = {**citation(1, 1, quote), "supports_statement": True}
    model = ScriptedModel(item["content"], repairs(patch))
    result = list(answer_events("论文怎样处理不确定样本？", [item], model))[-1]["data"]
    assert len(model.prompts) == 2
    for _, prompt in model.prompts:
        assert clipped not in prompt and WEIGHT in prompt
    assert result["citation_repair"]["status"] == ("accepted" if accepted else "failed")
    assert result["mode"] == ("llm" if accepted else "local_evidence")
    if accepted:
        assert result["answer"] == "模型为不确定样本重新加权 [1]。"
        assert result["checks"][0]["status"] == "partial"


@pytest.mark.parametrize("assessment", [{}, {"supports_statement": False}, {"supports_statement": "true"}])
def test_authentic_quote_without_explicit_support_cannot_cite_a_paraphrase(assessment):
    draft = "该方法可以识别图像中遮挡的物体。"
    patch = {**citation(1, 1, FILTER + "."), **assessment}
    model, _, result = replay(draft, repairs(patch))
    assert len(model.prompts) == 2
    assert result["mode"] == "local_evidence" and result["citation_repair"]["status"] == "failed"
    assert draft not in result["answer"]


@pytest.mark.parametrize("internal_refs", ["[1, 2]", "［7，8］"])
def test_paper_bibliography_numbers_do_not_become_answer_citations(internal_refs):
    quote = f"The model reweights the uncertain examples described by earlier studies {internal_refs}."
    item = evidence(1, f"The model has a different strategy. {quote}")
    other = evidence(2, "Other protocols train separate models.")
    draft = "模型重新调整了不确定样本的权重。"
    patch = {**citation(1, 1, quote), "supports_statement": True}
    model = ScriptedModel(draft, repairs(patch))
    result = list(answer_events("How does the model reweight uncertain examples?", [item, other], model))[-1]["data"]
    assert len(model.prompts) == 2
    if result["mode"] == "llm":
        assert result["answer"] == "模型重新调整了不确定样本的权重 [1]。"
        assert result["citations"] == {"valid": True, "used": [1], "invalid": []}
        assert result["checks"][0]["citation_indices"] == [1]
    else:
        assert result["mode"] == "local_evidence"
        assert result["citation_repair"]["status"] == "failed"
        assert internal_refs not in result["answer"]
        extracted = next(check for check in result["checks"] if "examples described" in check["statement"])
        assert extracted["citation_indices"] == [1] and extracted["source_located"]
        assert internal_refs in result["sources"][0]["provenance"][0]["evidence_text"]


def test_terminal_reference_does_not_cover_the_preceding_chinese_semicolon_clause():
    one = "第一篇论文过滤含糊输入"
    two = "第二篇论文重新加权不确定样本"
    model = ScriptedModel(f"{one}；{two} [2]。", repairs(citation(1, 1, one + "。")))
    papers = [evidence(1, one + "。"), evidence(2, two + "。")]
    result = list(answer_events("两篇论文怎样处理输入？", papers, model))[-1]["data"]
    assert len(model.prompts) == 2 and result["citation_repair"]["status"] == "accepted"
    assert result["answer"] == f"{one} [1]；{two} [2]。"
    first, second = result["checks"]
    assert first["citation_indices"] == [1] and second["citation_indices"] == [2]
    assert first["citation_attribution"] == {"source": 1, "quotes": [one + "。"], "basis": "verbatim"}
    assert "citation_attribution" not in second


def test_two_sentences_from_one_source_can_jointly_support_a_chinese_paraphrase():
    quotes = ["The model filters ambiguous inputs.", "The remaining uncertain examples are reweighted."]
    statement = "该模型过滤含糊输入，并重新加权保留的不确定样本"
    patch = {**citation(1, 1, quotes), "supports_statement": True}
    model = ScriptedModel(statement + "。", repairs(patch))
    result = list(answer_events("模型怎样处理输入？", [evidence(1, " ".join(quotes))], model))[-1]["data"]
    assert len(model.prompts) == 2 and result["citation_repair"]["status"] == "accepted"
    assert result["answer"] == statement + " [1]。"
    check, = result["checks"]
    assert check["citation_indices"] == [1] and check["status"] == "partial"
    assert check["citation_attribution"] == {"source": 1, "quotes": quotes, "basis": "model_entailment"}
