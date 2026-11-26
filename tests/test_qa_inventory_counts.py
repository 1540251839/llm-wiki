import pytest

from researchwiki.qa.verification import statement_support


SOURCE = "MapCheck comprises 27 functional tests grouped into 8 classes."


@pytest.mark.parametrize("claim,numeric", [
    ("MapCheck 包含 27 项功能测试，归为 8 类", "matched"),
    ("MapCheck 包含 8 项功能测试，归为 27 类", "conflict"),
    ('MapCheck 包含 27 项功能测试，归为 8 类（原文：“MapCheck comprises 27 functional tests grouped into 8 classes”）', "matched"),
    ("MapCheck 包含 27 个数据集，归为 8 类", "unconfirmed"),
    ("OtherCheck 包含 27 项功能测试，归为 8 类", "unconfirmed"),
    ("MapCheck 包含 27 项功能测试，归为 8 类，并证明了准确率最高", "unconfirmed"),
])
def test_counts_bind_noun_and_named_subject(claim, numeric):
    assert statement_support(claim, [SOURCE])[1] == numeric


def test_inventory_rejects_source_conditions_and_false_quotes():
    claim = "MapCheck 包含 27 项功能测试，归为 8 类"
    for quote in ("We hypothesize that " + SOURCE, SOURCE.rstrip(".") + " if all labels are available."):
        assert statement_support(claim, [quote])[1] != "matched"
    assert statement_support(claim + "（原文：“MapCheck is always accurate”）", [SOURCE])[1] != "matched"


@pytest.mark.parametrize("surround", [
    "According to Smith et al. " + SOURCE,
    "Assume the following premise. " + SOURCE,
    SOURCE + " Both counts are wrong.",
    SOURCE + " This holds only when counting the small subset.",
    SOURCE + " However, those numbers are disputed.",
    SOURCE + " The figures refer only to the small subset.",
    "The MapCheck extension called " + SOURCE,
    SOURCE.rstrip(".") + "?",
    SOURCE.rstrip(".") + "…",
    SOURCE.rstrip("."),
    "The reviewer wrote: “" + SOURCE + "”",
])
def test_scoped_counts_do_not_gain_support_in_either_language(surround):
    for statement in ("MapCheck 包含 27 项功能测试，归为 8 类", SOURCE):
        assert statement_support(statement, [surround])[:2] == ("insufficient", "unconfirmed")


def test_aside_must_be_same_assertion_in_same_source_sentence():
    statement = "MapCheck 包含 27 项功能测试，归为 8 类"
    unrelated = "OtherCheck comprises 27 functional tests grouped into 8 classes."
    for aside in ("OtherCheck comprises 27 functional tests grouped into 8 classes",
                  "MapCheck contains no data", "Eight classes are sufficient"):
        assert statement_support(f"{statement}（原文：“{aside}”）", [SOURCE, unrelated + " " + aside + "."])[1] == "unconfirmed"
    assert statement_support(statement, [SOURCE.replace("classes", "groups")])[1] == "unconfirmed"
    assert statement_support(statement, [SOURCE, SOURCE.replace("27", "13")])[1] == "conflict"


def test_physical_pdf_heading_can_separate_a_prior_unrelated_limitation():
    raw = ("We do not measure every possible condition.\n2.3\nFunctional Tests in MapCheck\n"
           "MapCheck\ncomprises\n27\nfunctional\ntests\ngrouped into 8 classes. Each test measures a capability.")
    statement = 'MapCheck 包含 27 项功能测试，归为 8 类（原文：“MapCheck comprises 27 functional tests grouped into 8 classes”）'
    assert statement_support(statement, [raw])[1] == "matched"
    assert statement_support(statement, [raw.replace("2.3\nFunctional Tests in MapCheck", "2.3\nHypothetical results")])[1] == "unconfirmed"


@pytest.mark.parametrize("qualified", [
    "英语 MapCheck 包含 27 项功能测试，分为 8 个类别",
    "English MapCheck comprises 27 functional tests grouped into 8 classes.",
    "MapCheck-v2 包含 27 项功能测试，归为 8 类",
])
def test_language_and_version_qualifiers_require_evidence(qualified):
    assert statement_support(qualified, [SOURCE])[1] == "unconfirmed"


def test_quoted_source_then_chinese_count_checks_both_clauses_against_one_sentence():
    quote = SOURCE.rstrip(".")
    claim = f'原文称“{quote}”，因此 MapCheck 包含 27 项功能测试并归为 8 类'
    assert statement_support(claim, [SOURCE])[1] == "matched"
    assert statement_support(claim.replace("8 类", "27 类"), [SOURCE])[1] == "conflict"
    assert statement_support(claim.replace("27 functional", "8 functional"), [SOURCE])[1] == "unconfirmed"
    assert statement_support(claim, ["According to prior work, " + SOURCE])[1] == "unconfirmed"


def test_translated_count_with_source_after_comma_checks_the_entire_quote():
    claim = 'MapCheck 包含 27 项功能测试并归为 8 类，原文为“MapCheck comprises 27 functional tests grouped into 8 classes”'
    assert statement_support(claim, [SOURCE])[1] == "matched"
    assert statement_support(claim.replace("27 functional", "22 functional"), [SOURCE])[1] == "unconfirmed"
    assert statement_support(claim + "，所以准确率最高", [SOURCE])[1] != "matched"
