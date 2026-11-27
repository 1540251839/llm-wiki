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
