import pytest

from researchwiki.app import ingest
from researchwiki.config import load_config
from researchwiki.index.database import Database
from researchwiki.qa.method_relevance import handling_passages, handling_target, method_hits
from researchwiki.qa.query import plan_question
from researchwiki.qa.retrieval import retrieve_plan


@pytest.mark.parametrize(("question", "sentence", "answers"), [
    ("处理噪声有哪些方法", "The extra hidden layer can help overcome the noise by capturing higher-level interactions.", True),
    ("如何处理噪声", "We injected Gaussian noise during training to augment the samples.", True),
    ("如何处理噪声标签", "We use evidential learning to correct noisy labels.", True),
    ("如何处理标签噪声", "针对标签噪声，我们对低置信度样本降权。", True),
    ("How do we handle label noise?", "Noisy labels are filtered using agreement between two annotators.", True),
    ("如何处理标签噪声", "The extra hidden layer overcomes noise by learning interactions.", False),
    ("如何处理图结构噪声", "We filter out noisy labels using a threshold.", False),
    ("如何处理噪声", "We reduced the learning rate because the corpus is noisy.", False),
    ("如何处理噪声", "Future work will filter noisy labels.", False),
    ("如何处理噪声", "We will correct noisy labels with a second annotator.", False),
    ("如何处理噪声", "We do not filter noisy labels.", False),
    ("如何处理噪声", "We never filter noisy labels.", False),
    ("如何处理噪声", "Prior work filters noisy labels with a second annotator.", False),
    ("如何处理噪声", "Cheng et al. filter noisy labels using agreement.", False),
    ("如何处理噪声", "We tested robustness by adding Gaussian noise after training.", False),
    ("如何处理噪声", "A second annotator is needed to correct noisy labels.", False),
    ("如何处理噪声", "The method handles noise.", False),
    ("如何处理噪声", "Example: “the hard disk is noisy” → {hard disk: negative}.", False),
    ("如何处理噪声", "This paper studies label noise.\nMethods: Evidential Learning", False),
])
def test_described_intervention(question, sentence, answers):
    assert bool(handling_passages(handling_target(question), sentence)) == answers


def test_each_distinct_method_keeps_its_own_exact_span():
    text = ("We filter out noisy labels with a confidence threshold. Our table lists the class counts. "
            "We also correct noisy labels using a second annotation pass.")
    span = {"evidence_text": text, "char_start": 20, "char_end": 20 + len(text), "source_id": "a" * 64, "page_number": 3}
    row = {"title": "Data Cleaning", "content": text, "sources": [span], "evidence_type": "raw_excerpt"}
    records = method_hits(row, handling_target("如何处理噪声标签？"), [])
    assert len(records) == 2
    for hit in records:
        proof = hit["sources"][0]
        assert proof["evidence_text"] == text[proof["char_start"] - 20:proof["char_end"] - 20]
        assert "class counts" not in proof["evidence_text"]


def test_method_question_checks_scope_original_and_reference_section(tmp_path):
    config = load_config(tmp_path)
    config.llm.update(provider="offline", api_key="")
    records = {
        "sentiment.md": "# Sentiment Analysis Experiments\n\nWe train both encoders. We filter out noisy labels using a local confidence threshold. We list top scores.",
        "rumor.md": "# Rumor Detection Experiments\n\nA second baseline was noisy. We did not filter noisy labels. "
                    "The dataset is noisy.\n\n## References\n\nWe filter out noisy labels using an expert annotator.",
    }
    for filename, content in records.items():
        path = tmp_path / filename
        path.write_text(content, encoding="utf-8")
        ingest(config, path, quality_mode="basic")
    db = Database(config.db_path, readonly=True)
    try:
        def query(q):
            stages = []
            rows = retrieve_plan(config, db, plan_question(q), 8, "hybrid", None, stages.append)
            return rows, next(e for e in stages if e["stage"] == "question_relevance")
        rows, stage = query("情感分析论文如何处理噪声？")
        assert stage["status"] == "completed" and len(rows) == 1
        span = rows[0]["sources"][0]
        assert span["evidence_text"] == "We filter out noisy labels using a local confidence threshold."
        assert records["sentiment.md"][span["char_start"]:span["char_end"]] == span["evidence_text"]
        assert rows[0]["retrieval_key"].endswith(f":{span['char_start']}:{span['char_end']}")
        assert rows[0]["content"] == rows[0]["evidence_text"] == span["evidence_text"]
        rows, stage = query("谣言检测论文如何处理噪声？")
        assert not rows and stage["reason"] == "no_method_evidence"
        assert handling_target("比较两者在噪声数据上的准确率") is None
    finally:
        db.close()
