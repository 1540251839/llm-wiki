import pytest

from researchwiki.qa.verification import locate_statement_span, verify_answer


@pytest.mark.parametrize(("body", "selected"), [
    ("- 研究采用投票确定标签。", "研究采用投票确定标签"),
    ("- **研究采用投票**确定标签。", "**研究采用投票**确定标签"),
    ("- **研究**采用__投票__确定**标签**。", "**研究**采用__投票__确定**标签**"),
    ("方法：__研究采用投票确定标签。__", "__研究采用投票确定标签。__"),
    ("另一项结果 [2]。**研究采用投票确定标签**。", "**研究采用投票确定标签**"),
])
def test_span_maps_a_verified_statement_back_to_its_markdown(body, selected):
    statement = "研究采用投票确定标签"
    start, end = locate_statement_span(body, statement)
    assert body[start:end] == selected
    revised = body[:end] + " [1]" + body[end:]
    checks = verify_answer(revised, [{"citation_index": i, "provenance": []} for i in (1, 2)])
    assert [(row["statement"], row["citation_indices"]) for row in checks if row["statement"] == statement] == [
        (statement, [1])
    ]


@pytest.mark.parametrize(("body", "statement"), [
    ("**采用投票**。采用投票。", "采用投票"),
    ("aaa", "aa"),
    ("**第一句。第二句。**", "第一句"),
    ("正文。", "其他内容"),
    ("正文。", ""),
])
def test_span_refuses_ambiguous_or_unlocatable_insertions(body, statement):
    assert locate_statement_span(body, statement) is None
