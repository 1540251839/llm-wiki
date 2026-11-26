import json

import pytest

from researchwiki.qa.engine import answer_events


class Model:
    enabled, model, provider = True, "unit", "fixture"
    def __init__(self, *output):
        self.output = iter(output)
        self.calls = []

    def stream_generate(self, system, user, **kwargs):
        self.calls.append((system, user))
        for chunk in next(self.output):
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk


def run(question, model, rows=(), **options):
    return list(answer_events(question, list(rows), model, {"answer_policy": "augmented", **options}))


def test_empty_library_concept_answer_streams_without_paper_references():
    model = Model(["注意力为不同位置的表示分配权重。\n\n", "这可以建模较远的依赖。"])
    events = run("什么是 Transformer？", model)
    data = events[-1]["data"]
    assert data["mode"] == "model_knowledge" and data["sources"] == [] and data["citations"]["used"] == []
    assert [r["kind"] for r in data["statements"]] == ["general_knowledge"] * 2
    assert "".join(e["data"]["text"] for e in events if e["event"] == "delta") == data["answer"]
    assert len(model.calls) == 1 and "without local paper evidence" in model.calls[0][0]


@pytest.mark.parametrize("q,opts", [
    ("什么是 Transformer？", {"answer_policy": "grounded"}),
    ("什么是 Transformer？", {"allow_general_knowledge": False}),
    ("仅根据论文解释什么是 Transformer", {}),
    ("什么是 Transformer？", {"source_restricted": True}),
    ("什么是 Transformer？", {"retrieval_error": True}),
    ("Bi-GCN 在 Weibo 上的准确率是多少？", {"research_intent": "concept_explanation"}),
])
def test_paper_facts_and_explicit_scopes_cannot_use_empty_library_fallback(q, opts):
    model = Model()
    assert run(q, model, **opts)[-1]["data"]["mode"] == "no_evidence"
    assert not model.calls


def test_interrupted_model_stream_is_cleared_without_another_model_call():
    model = Model(["注意力是一种加权聚合机制。\n\n", OSError()])
    events = run("什么是 Transformer？", model)
    assert [e["event"] for e in events] == ["status", "delta", "reset", "result"]
    assert events[-1]["data"]["statements"] == [] and len(model.calls) == 1


def test_client_closing_stream_never_triggers_a_fallback_generation():
    model = Model(["这是通用解释。\n\n", "剩余知识。"])
    stream = answer_events("什么是 Transformer？", [], model, {"answer_policy":"augmented"})
    next(stream)
    assert next(stream)["event"] == "delta"
    stream.close()
    assert len(model.calls) == 1

def paper(text="The system encodes messages in chronological order."):
    return {"title": "Chronological Encoding", "evidence_type": "raw_excerpt", "content": text,
            "retrieval_key": "raw:demo", "retrieval_signals": ["original_text"], "sources": [
                {"source_id": "c" * 64, "source_hash_verified": True, "page_number": 1,
                 "evidence_text": text, "char_start": 20, "char_end": 20 + len(text)}]}


def row(text, kind, refs=(), dependencies=()):
    return {"text": text, "kind": kind, "evidence_ids": list(refs), "depends_on": list(dependencies)}


def statements(*rows):
    return [json.dumps({"statements": rows}, ensure_ascii=False)]


def review(*rows):
    return [json.dumps({"reviews": rows}, ensure_ascii=False)]


def test_augmented_answers_keep_checked_parts_when_one_patch_is_missing():
    fact = paper()["content"]
    missing = "The classifier also records message authors."
    source = paper(fact + " " + missing)
    draft = statements(row(fact, "source_fact", [1]), row(missing, "source_fact"),
                       row("The paper reports 96% accuracy.", "analysis", [18]),
                       row("因此这一版本能胜过所有基线。", "analysis", dependencies=[3]),
                       row("可考虑在新领域中另设对照组。", "analysis"))
    fixed = {"statement_id": 1, "source": 1, "quote": missing, "supports_statement": True}
    model = Model(draft, review(fixed))
    events = run("如何设计分类模型？", model, [source], qa_variant="B3")
    result = events[-1]["data"]
    assert result["mode"] == "partial_answer" and result["citations"]["used"] == [1]
    assert len(model.calls) == 2
    assert [s["text"] for s in result["statements"]] == [fact, missing, "可考虑在新领域中另设对照组。"]
    assert result["citation_repair"]["repaired_statement_ids"] == [2]
    assert result["citation_repair"]["omitted_statement_ids"] == [3, 4]
    assert "96%" not in result["answer"] and "[18]" not in result["answer"]
    assert "无法确认" in result["answer"] and "研究分析" in result["answer"]
    assert all('"evidence_ids"' not in e["data"]["text"] for e in events if e["event"] == "delta")


def test_mislabeled_fact_cannot_bypass_semantic_entailment_or_location():
    source = paper()
    model = Model(statements(row("Bi-GCN 包含专用语音模块。", "general_knowledge"),
                             row("误差可能来自标注不一致。", "general_knowledge")), review())
    result = run("常见误差来自哪里？", model, [source])[-1]["data"]
    assert result["mode"] == "partial_answer"
    assert "语音模块" not in result["answer"] and result["citations"]["used"] == []
    source["sources"][0]["char_start"] = 0   # invalidates the span length
    model = Model(["一般学术解释。"])
    result = run("如何分析误差？", model, [source])[-1]["data"]
    assert result["mode"] == "model_knowledge" and not result["sources"]
    assert "Chronological Encoding" not in model.calls[0][1]


def test_markdown_answer_with_real_but_unrelated_reference_is_also_reviewed():
    model = Model(["Evidence Linking preserves source locations [1]."], review())
    result = run("What does Evidence Linking do?", model, [paper()])[-1]["data"]
    assert result["mode"] == "no_evidence" and "preserves" not in result["answer"]
    assert len(model.calls) == 2


def test_wrong_numeric_condition_stays_blocked_even_if_reviewer_approves():
    original = "Test accuracy on Weibo was 80%."
    model = Model(statements(row("Test accuracy on Weibo was 99%.", "source_fact", [1]),
                             row("Model validation should match the deployment conditions.", "analysis")),
                  review({"statement_id": 1, "source": 1, "quote": original, "supports_statement": True}))
    result = run("如何分析模型的泛化性能？", model, [paper(original)])[-1]["data"]
    assert "99%" not in result["answer"] and result["mode"] == "partial_answer"


@pytest.mark.parametrize("variant,expected", [("B2", "no_evidence"), ("B3", "augmented_answer")])
def test_relink_is_a_distinct_ablation(variant, expected):
    quote = paper()["content"]
    model = Model(statements(row(quote, "source_fact", [99])),
                  review({"statement_id": 1, "source": 1, "quote": quote, "supports_statement": True}))
    result = run("论文的处理顺序是什么？", model, [paper()], qa_variant=variant)[-1]["data"]
    assert result["mode"] == expected and "[99]" not in result["answer"]


def test_partial_verbatim_claim_never_picks_up_an_unrelated_extra_reference():
    quote = paper()["content"]
    model = Model(statements(row(quote, "source_fact", [1, 7])),
                  review({"statement_id": 1, "source": 1, "quote": quote, "supports_statement": True}))
    result = run("论文的流程是什么？", model, [paper()])[-1]["data"]
    assert result["citations"]["used"] == [1] and result["citation_repair"]["attempts"] == 1


@pytest.mark.parametrize("question", [
    "谣言检测的难点在哪里？", "列举文本分类常见的误差来源", "如何看待多模态模型的局限？",
    "谣言检测常用哪些数据集？", "什么是精确率？",
])
def test_general_research_questions_work_with_empty_library(question):
    result = run(question, Model(["以下是一般性说明。"]))[-1]["data"]
    assert result["mode"] == "model_knowledge"


@pytest.mark.parametrize("fabrication", ["Bi-GCN 包含声纹模块。", "AlphaNet 使用了声纹模块。",
                                        "检测精确率是 0.97。", "实验显示新模型更稳定。"])
def test_fabricated_specifics_filtered_even_without_any_sources(fabrication):
    model = Model([f"通用方法涉及特征表示。\n\n{fabrication}"])
    result = run("介绍一些分类思路。", model)[-1]["data"]
    assert fabrication not in result["answer"] and result["citations"]["used"] == []


def test_disabled_repair_fails_local_statement_with_no_valid_citation():
    original = paper()["content"]
    model = Model(statements(row(original, "source_fact", [1]), row("A second study uses it.", "source_fact")),
                  review({"statement_id": 1, "source": 1, "supports_statement": True, "quote": original}))
    result = run("这些论文的流程是什么？", model, [paper()], citation_repair_attempts=0)[-1]["data"]
    assert result["mode"] == "partial_answer"
    assert result["citation_repair"]["attempts"] == 0
    assert [s["text"] for s in result["statements"]] == [original]


def test_repair_cannot_replace_an_unsupported_claim_with_an_unrelated_true_sentence():
    original = "The model encodes text."
    model = Model(statements(row("The system identifies masked speech.", "source_fact"),
                             row("可尝试设置一个独立的验证集。", "analysis")),
                  review({"statement_id": 1, "source": 1, "quote": original, "replacement": original,
                          "supports_statement": True}))
    result = run("如何设计分类模型？", model, [paper(original)])[-1]["data"]
    assert result["mode"] == "partial_answer"
    assert all(item["kind"] == "analysis" for item in result["statements"])
    assert original not in result["answer"]


@pytest.mark.parametrize("proposed,accepted", [
    ({"source": 1, "sentence_id": 1, "supports_statement": True}, True),
    ({"source": 1, "sentence_id": 2, "supports_statement": True}, False),
    ({"source": 9, "sentence_id": 1, "supports_statement": True}, False),
    ({"source": 1, "sentence_id": 1, "quote": "Another sentence.", "supports_statement": True}, False),
    ({"source": 1, "sentence_id": 1, "supports_statement": False}, False),
])
def test_review_sentence_ids_resolve_only_within_the_actual_numbered_original(proposed, accepted):
    model = Model(statements(row("此方法按时间顺序编码消息。", "source_fact", [1])),
                  review({"statement_id": 1, **proposed}))
    result = run("如何设计分类模型？", model, [paper()], compact_review=True)[-1]["data"]
    assert (result["mode"] == "augmented_answer") is accepted
    if accepted:
        att = result["checks"][0]["citation_attribution"]
        assert att["quotes"] == [paper()["content"]]
