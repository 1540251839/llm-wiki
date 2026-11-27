from researchwiki.research.coverage import assess, coverage_record, gap_target


def row(sid, key, text):
    return {
        "retrieval_key": key,
        "content": text,
        "evidence_type": "raw_excerpt",
        "sources": [
            {
                "source_id": sid,
                "source_hash_verified": True,
                "evidence_text": text,
                "page_number": 1,
                "char_start": 0,
                "char_end": len(text),
            }
        ],
    }


def test_missing_paper_gets_a_relevant_seat_before_truncation():
    a, b, c = "one", "two", "irrelevant"
    hits = [
        row(a, "a1", "Our model uses a recursive encoder."),
        row(a, "a2", "Our model uses a larger recursive encoder."),
        row(b, "b1", "We propose a compositional encoder."),
        row(c, "c1", "The catalogue documents mechanical clocks."),
    ]
    catalog = {"P1": (a, "A"), "P2": (b, "B"), "P3": (c, "C")}
    tasks = [{"id": 1, "catalog": catalog, "query": "encoder"}]
    kept, needs = assess("Compare encoder architectures", tasks, hits, [a, b, c], 2)
    assert {h["sources"][0]["source_id"] for h in kept} == {a, b}
    assert assess("Compare encoder architectures", tasks, hits, [], 2)[0]
    target = gap_target(tasks, [{"evidence_ids": ["E1"]}], [a, b, c], kept, needs)
    assert target[1] == "P3"
    ctx = [
        {"citation_index": 1, "retrieval_key": "a1", "provenance": hits[0]["sources"]},
        {"citation_index": 2, "retrieval_key": "b1", "provenance": hits[2]["sources"]},
    ]
    result = {
        "statements": [
            {
                "text": "A uses an encoder",
                "kind": "source_fact",
                "verification": "model_entailment",
                "evidence_ids": [1],
            },
            {
                "text": "Try B in a new experiment",
                "kind": "analysis",
                "verification": "model_only",
                "evidence_ids": [2],
            },
        ]
    }
    coverage = coverage_record(
        "Compare encoder architectures", [a, b, c], kept, needs, ctx, result, catalog, [], {}
    )
    assert [p["stage"] for p in coverage["papers"]] == [
        "cited_finding",
        "generation_omission",
        "retrieval_gap",
    ]


def test_context_background_or_a_facet_word_does_not_answer_a_method_question():
    raw = row(
        "one",
        "a",
        "We use a recursive encoder to learn a representation. Our method is motivated by earlier work.",
    )
    task = {"id": 1, "catalog": {"P1": ("one", "A")}, "query": "encoder"}
    _, needs = assess("方法？", [task], [raw], ["one"], 1)
    assert needs[0]["status"] == "direct"
    short = "Our method is motivated by earlier work."
    result = {
        "statements": [
            {"kind": "source_fact", "text": short, "verification": "extractive", "evidence_ids": [1]}
        ]
    }
    for packed, expected in [(short, "context_omission"), (raw["content"], "generation_omission")]:
        context = [
            {"citation_index": 1, "retrieval_key": "a", "provenance": row("one", "a", packed)["sources"]}
        ]
        coverage = coverage_record("方法？", ["one"], [raw], needs, context, result, task["catalog"], [], {})
        assert coverage["needs"][0]["stage"] == expected
        assert not coverage["needs"][0]["findings"]


def test_joint_b3_attribution_credits_only_each_papers_supported_clause():
    one = "We use mean pooling over words"
    two = "we split the data into 80% for training and 20% for testing"
    text = one + ", whereas " + two
    # Both contexts cover both facets; the answer describes just one per paper.
    rows = [
        row(
            s,
            k,
            "We use mean pooling over words. We split the data into 80% for training and 20% for testing.",
        )
        for s, k in [("one", "a"), ("two", "b")]
    ]
    catalog = {"P1": ("one", "A"), "P2": ("two", "B")}
    task = {"id": 1, "catalog": catalog, "query": "pooling"}
    question = "方法？协议？"
    _, needs = assess(question, [task], rows, ["one", "two"], 2)
    ctx = [
        {"citation_index": i, "retrieval_key": r["retrieval_key"], "provenance": r["sources"]}
        for i, r in enumerate(rows, 1)
    ]
    result = {
        "statements": [
            {"text": text, "kind": "source_fact", "verification": "model_entailment", "evidence_ids": [1, 2]}
        ]
    }

    def coverage():
        return coverage_record(question, ["one", "two"], rows, needs, ctx, result, catalog, [], {})

    assert not any(p["findings"] for p in coverage()["papers"])
    result["checks"] = [
        {
            "statement": text,
            "source_located": True,
            "citation_indices": [1, 2],
            "citation_attribution": {
                "basis": "joint_entailment",
                "components": [{"source": 1, "part": one}, {"source": 2, "part": two}],
            },
        }
    ]
    report = coverage()
    assert [p["findings"] for p in report["papers"]] == [[one], [two]]
    assert {(n["source_id"], n["need"]) for n in report["needs"] if n["stage"] == "cited_finding"} == {
        ("one", "method"),
        ("two", "conditions"),
    }


def test_no_retrieval_preserves_paper_facet_gaps(tmp_path):
    from contextlib import closing
    from researchwiki.config import load_config
    from researchwiki.app import initialize
    from researchwiki.index.database import Database
    from researchwiki.research.runtime import ResearchRun
    from researchwiki.research.supervisor import run_analysis

    cfg = load_config(tmp_path)
    cfg.llm.update(provider="none", api_key="")
    initialize(cfg)
    with closing(Database(cfg.db_path)) as db:
        db.upsert_paper("a" * 64, "One paper", [], None, "", "", "INDEXED")
    result = run_analysis(cfg, ResearchRun(cfg), "论文的方法与实验条件？", source_ids=["a" * 64])
    assert result["mode"] == "no_evidence"
    assert {(n["need"], n["stage"]) for n in result["research_coverage"]["needs"]} == {
        ("method", "retrieval_gap"),
        ("conditions", "retrieval_gap"),
    }
