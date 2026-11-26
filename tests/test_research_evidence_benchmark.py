from pathlib import Path
from runpy import run_path

benchmark = run_path(str(Path(__file__).parents[1] / "benchmarks" / "research_evidence.py"))
score, summarize = benchmark["score"], benchmark["summarize"]


def test_replay_requires_half_an_anchor_in_one_hash_verified_span():
    gold = [{"source_id": "a", "page": 2, "start": 100, "end": 200}]
    def value(start, end, **overrides):
        return {"source_id": "a", "page_number": 2, "char_start": start, "char_end": end,
                "source_hash_verified": True, **overrides}
    misses = [{"sources": [value(100, 149), value(151, 200), value(100, 200, source_hash_verified=False),
                           value(100, 200, page_number=1), value(100, 200, source_id="b")]}]
    assert score(gold, misses, "sources")["recall"] == 0
    rows = misses + [{"sources": [value(150, 211)]}]
    assert score(gold, rows, "sources") == {"anchors": 1, "ranks": [2], "recall": 1.0, "reciprocal_rank": 0.5}


def test_replay_metrics_use_separate_experiment_and_abstention_populations():
    stats = {"used_chars": 253, "page_budget_chars": 1000, "channels": {"raw_queries": 1}}
    metric = {"recall": .5, "reciprocal_rank": 1}
    rows = [{"split": "dev", "type": "fact", "population": "span", "retrieved_score": metric,
             "packed_score": metric, **stats},
            {"split": "holdout", "type": "experiment", "population": "experiment"},
            {"split": "dev", "type": "unanswerable", "population": "unanswerable", "offline_abstained": False, **stats}]
    summary = summarize(rows)
    assert summary["retrieved"] == {"n": 1, "recall_at_k": .5, "mrr": 1.0}
    assert summary["counts"] == {"span": 1, "unanswerable": 1, "experiment": 1}
    assert summary["unanswerable_offline"] == {"n": 1, "abstained": 0}
    assert summary["channel_totals"]["raw_queries"] == 2
