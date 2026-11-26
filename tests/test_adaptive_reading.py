import pytest

from researchwiki.qa.query import plan_question
from researchwiki.qa.adaptive_reading import _paper_order


@pytest.mark.parametrize(
    "question,depth",
    [
        ("指标是多少？", "sentence"),
        ("模块原理是什么？", "passage"),
        ("这个呢？", "passage"),
        ("Bi-GCN 是怎么做的？", "section"),
        ("两篇论文的区别？", "section"),
    ],
)
def test_reading_granularity(question, depth):
    assert plan_question(question)["reading_depth"] == depth


def test_shortlist_uses_best_hits_and_task_not_chunk_count():
    titles = {
        "one": "Rumor Detection with Trees",
        "two": "Rumor Detection with Text",
        "other": "Sentiment Analysis",
    }

    class Papers:
        def get_paper(self, sid):
            return {"title": titles[sid]}

    rows = [
        {"sources": [{"source_id": sid}], "content": "related text"}
        for sid in ["one", "other", *(["two"] * 30)]
    ]
    order = _paper_order(Papers(), rows, {"keywords_en": ["rumor detection"]})
    assert order == ["one", "two"]


@pytest.mark.parametrize(("question", "profile"), [
    ("谣言检测有哪些方法？", "overview"), ("两篇论文有什么区别？", "compare"),
    ("还能如何创新？", "innovation"), ("这个模型有哪些不足？", "limitations"),
    ("怎样设计模型架构？", "methods"), ("12 小时内的准确率是多少？", "number"),
])
def test_b3_guidance_follows_the_question(question, profile):
    from researchwiki.qa.query import answer_profile

    assert answer_profile(question, plan_question(question)) == profile
