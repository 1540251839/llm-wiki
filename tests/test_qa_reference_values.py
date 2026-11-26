import pytest
from researchwiki.qa.verification import statement_support, verify_answer

SPLIT = "For the StreamSet dataset, we keep the same splitting scheme (approximately 13:1) in the raw data."
RATIO_CLAIM = "研究使用 StreamSet 数据集，并保持原始数据约 13:1 的划分方案"
CAPTION = "Table 2: Detection results (R: Relevant; N: Non-relevant)\n(a) StreamSet dataset"
TABLE_CLAIM = "Table 2 也在 StreamSet 数据集上报告了检测结果"


@pytest.mark.parametrize("claim,quote", [
    (RATIO_CLAIM, SPLIT), (TABLE_CLAIM, CAPTION),
    (TABLE_CLAIM.replace("Table 2", "表2"), CAPTION),
    (TABLE_CLAIM, CAPTION.replace("Table 2:", "Table 2.")),
])
def test_dataset_metadata_is_not_a_performance_measurement(claim, quote):
    assert statement_support(claim, [quote])[:2] == ("partial", "matched")


@pytest.mark.parametrize("claim,quote", [
    (RATIO_CLAIM.replace("13:1", "1:13"), SPLIT),
    (RATIO_CLAIM.replace("约 ", "精确为 "), SPLIT),
    (RATIO_CLAIM.replace("StreamSet", "StreamSet15"), SPLIT),
    (RATIO_CLAIM.replace("划分方案", "训练集与测试集划分方案"), SPLIT),
    (RATIO_CLAIM.replace("划分方案", "随机划分方案"), SPLIT),
    (RATIO_CLAIM, SPLIT.replace("we keep", "previous authors keep")),
    (RATIO_CLAIM, SPLIT.replace("we keep", "we do not keep")),
    (RATIO_CLAIM, SPLIT.replace("splitting scheme", "class frequency ratio")),
    (RATIO_CLAIM, "We use the StreamSet dataset. We split the Other data approximately 13:1."),
    (TABLE_CLAIM.replace("2", "3"), CAPTION),
    (TABLE_CLAIM.replace("Table", "Figure"), CAPTION),
    (TABLE_CLAIM.replace("StreamSet", "OtherSet"), CAPTION),
    (TABLE_CLAIM.replace("StreamSet", "推特"), CAPTION),
    (TABLE_CLAIM.replace("报告了检测结果", "证明模型显著提高了检测结果"), CAPTION),
    (TABLE_CLAIM.replace("StreamSet", "OtherSet"), CAPTION + "\nTable 3: Results on OtherSet"),
    ("表 2 报告 StreamSet 准确率为 80%", CAPTION),
])
def test_metadata_remains_bound_to_dataset_conditions_and_citation(claim, quote):
    assert statement_support(claim, [quote])[0] in {"insufficient", "conflict"}


def test_unrelated_reference_does_not_supply_a_dataset_label_or_ratio():
    values = [SPLIT.replace("13:1", "4:1"), SPLIT.replace("StreamSet", "OtherSet")]
    sources = [{"citation_index": i, "provenance":[{"evidence_text": v, "page_number": 1,
                "char_start": 0, "char_end":len(v), "source_hash_verified":True}]} for i, v in enumerate(values,1)]
    assert verify_answer(RATIO_CLAIM + "[1][2]。", sources)[0]["status"] == "insufficient"


def dataset_source(index, title, text):
    return {"citation_index": index, "title": title, "retrieval_signals": ["dataset_usage"],
            "provenance": [{"evidence_text": text, "page_number": 1, "char_start": 0, "char_end": len(text),
                            "source_hash_verified": True}]}


DECLARATIONS = [
    dataset_source(1, "Network Consistency for Observation", "We evaluate on North15 (Brown et al. 2015) "
                   "and South (Zu-\nbiaga et al., 2017)."),
    dataset_source(2, "Paper on Other Observations", "We use North16 (Brown et al. 2017) and South.")
]


def test_dataset_attribution_is_verified_on_its_own_reference():
    claim = "《Network Consistency》使用了 North15（Brown et al., 2015）和 South (Zubiaga et al., 2017) [1]。"
    check, = verify_answer(claim, DECLARATIONS)
    assert (check["status"], check["numerical_check"]) == ("partial", "matched")


def test_a_version_in_the_cited_title_cannot_verify_a_dataset_version():
    source = dataset_source(1, "BirdNet2 in 2025", "We evaluate our model on North15.")
    prefix = "《BirdNet2 in 2025》使用了 "
    assert verify_answer(prefix + "North15 [1]。", [source])[0]["status"] == "partial"
    assert verify_answer(prefix + "BirdNet2 [1]。", [source])[0]["status"] in {"insufficient", "conflict"}


@pytest.mark.parametrize("claim", [
    "该文使用 North15 (Brown et al. 2017) [1]",
    "该文使用 South (Brown et al. 2015) [1]",
    "该文使用 North15 (Other et al. 2015) [1]",
    "该文使用 North16 [1]",
    "该文使用 North15 和 InventedSet [1]",
    "《Network Consistency》使用 South [2]",
    "该文使用 North15（Brown et al., 2015），准确率为 94% [1]",
    "该文在 2017 年构建了 South [1]",
])
def test_dataset_year_or_identifier_cannot_verify_an_unrelated_assertion(claim):
    check, = verify_answer(claim, DECLARATIONS)
    assert check["status"] in ("insufficient", "conflict")


def test_uncited_dataset_names_still_require_citation_repair():
    checks = verify_answer("研究使用 North15 和 South；在这些数据集上进行了评估 [1]。", DECLARATIONS)
    assert not checks[0]["citation_exists"]
    assert checks[0]["status"] == "insufficient"


def test_bibliography_normalization_does_not_elevate_a_paraphrase_to_verbatim():
    source = dataset_source(1, "Testing the Network", "We use North15 (Brown et al., 2015).")
    shortened, = verify_answer("We use North15 [1].", [source])
    assert shortened["status"] == "partial"
    assert shortened["semantic_check"] == "not_run"
    literal, = verify_answer("We use North15 (Brown et al., 2015) [1].", [source])
    assert literal["status"] == "supported"
    assert literal["semantic_check"] == "extractive"


@pytest.mark.parametrize(("language", "expected"), [("zh-CN", "数据集"), ("en", "datasets")])
def test_dataset_usage_gap_explains_why_the_query_could_not_be_answered(language, expected):
    from researchwiki.qa.engine import answer_events
    events = list(answer_events("研究用了哪些数据集？", [], None,
                                {"no_dataset_usage_evidence": True, "wiki_language": language}))
    result = events[-1]["data"]
    assert result["mode"] == "no_evidence"
    assert result["reason"] == "no_dataset_usage_evidence"
    assert expected in result["answer"]
