"""Dataset inventory answers need the paper's own experimental declaration."""
import hashlib

import pytest

from researchwiki.app import _answer_evidence, ingest
from researchwiki.config import load_config
from researchwiki.qa.dataset_relevance import dataset_identity_question


@pytest.fixture
def library(tmp_path):
    config = load_config(tmp_path)
    config.retrieval.update(query_rewrite=False)
    papers = [
        ("Detecting Rumors on Microblogs",
         "We construct two datasets using Vega and Nova. We also use the Orion dataset for evaluation. "
         "We did not use the Sirius dataset. In future work we will evaluate on VegaXL."),
        ("Graph Networks for Rumor Detection",
         "We evaluate on three datasets: Vega15, Vega16, and Nova. "
         "Prior work used the OtherBench dataset."),
        ("Noise Labels in Hate Speech Detection",
         "We conduct experiments on two datasets: ToxicBench and HateChecks."),
    ]
    ids, texts = [], {}
    for i, (title, body) in enumerate(papers):
        path = tmp_path / f"paper-{i}.md"
        path.write_text(f"# {title}\n\n## Experiments\n\n{body}\n", encoding="utf-8")
        assert ingest(config, path, quality_mode="basic")["status"] == "indexed"
        sid = hashlib.sha256(path.read_bytes()).hexdigest()
        ids.append(sid)
        texts[sid] = path.read_text()
    return config, ids, texts


def test_real_entry_point_routes_and_locates_the_papers_own_datasets(library):
    config, ids, texts = library
    rows = _answer_evidence(config, "谣言检测用了哪些数据集", 8, "hybrid",
                            history=[{"question": "这些论文如何处理噪声标签"}])
    assert {r["sources"][0]["source_id"] for r in rows} == set(ids[:2])
    body = " ".join(row["content"] for row in rows)
    assert all(name in body for name in ("Vega15", "Vega16", "Nova", "Orion"))
    assert not any(name in body for name in ("ToxicBench", "OtherBench", "Sirius", "VegaXL"))
    for row in rows:
        span = row["sources"][0]
        assert row["verification_status"] == "raw_excerpt" and span["source_hash_verified"]
        assert "dataset_usage" in row["retrieval_signals"]
        assert row["content"] == texts[span["source_id"]][span["char_start"]:span["char_end"]]


def test_source_scope_unavailable_topics_and_channel_isolation(library):
    config, ids, _ = library
    rows = _answer_evidence(config, "Which datasets were used in rumor detection?", 8, "raw",
                            source_ids=[ids[1], ids[2]])
    assert {r["sources"][0]["source_id"] for r in rows} == {ids[1]}
    assert _answer_evidence(config, "谣言检测常用的数据集有哪些？", 8, "raw", source_ids=[ids[2]]) == []
    assert _answer_evidence(config, "气象预测用了哪些数据集？", 8, "hybrid") == []
    assert _answer_evidence(config, "谣言检测用了哪些数据集？", 8, "wiki") == []
    rows = _answer_evidence(config, "这些论文用了哪些数据集？", 8, "raw", source_ids=[ids[2]])
    assert rows and all(r["sources"][0]["source_id"] == ids[2] for r in rows)


@pytest.mark.parametrize("question", [
    "在这个数据集上用了哪些方法？", "哪些论文使用相同的数据集？", "哪个数据集的准确率最高？",
    "Which methods use this dataset?", "What is the accuracy on the dataset?",
])
def test_other_questions_keep_their_own_retrieval(question):
    assert not dataset_identity_question(question)


def test_large_selected_inventory_is_scoped_without_per_source_fanout(library, monkeypatch):
    import researchwiki.qa.retrieval as retrieval

    config, ids, _ = library
    search = retrieval.retrieve_hybrid
    root_queries = []

    def record(*args, **kwargs):
        root_queries.append(kwargs["source_id"])
        return search(*args, **kwargs)

    monkeypatch.setattr(retrieval, "retrieve_hybrid", record)
    selected = [*ids[:2], *(f"{i:064x}" for i in range(25))]
    rows = _answer_evidence(config, "这些论文用了哪些数据集？", 4, "raw", source_ids=selected)
    assert {r["sources"][0]["source_id"] for r in rows} == set(ids[:2])
    assert root_queries and len(root_queries) <= 4 and set(root_queries) == {""}
