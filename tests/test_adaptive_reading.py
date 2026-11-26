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
