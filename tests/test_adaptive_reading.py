import pytest

from researchwiki.qa.query import plan_question
from researchwiki.qa.adaptive_reading import _paper_order


@pytest.mark.parametrize(
    "question,depth",
    [
        ("指标是多少？", "sentence"),
        ("这篇论文的作者是谁？", "sentence"),
        ("这个模型结构是什么？", "section"),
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


def test_many_method_sections_survive_default_top_k(tmp_path):
    import hashlib
    from researchwiki.app import _answer_evidence, ingest
    from researchwiki.config import load_config

    config = load_config(tmp_path)
    config.retrieval["evidence_strategy"] = "A2"  # Wiki claims and original text together
    config.llm["api_key"] = ""
    path = tmp_path / "architecture.md"
    headings = ["Module " + chr(65+i) for i in range(12)]
    path.write_text("# Multi Stage Architecture\n\n## Methods\n\n" + "\n".join(
        f"### {h}\n\nThe encoder projects inputs through {h} to preserve context.\n" for h in headings))
    sid = hashlib.sha256(path.read_bytes()).hexdigest()
    ingest(config, path, quality_mode="basic")
    def read(limit):
        return _answer_evidence(config, "这篇论文用了什么方法？", limit, "raw", source_ids=[sid])
    assert set(headings) <= {row.get("section") for row in read(None)}
    assert len(read(2)) == 2
