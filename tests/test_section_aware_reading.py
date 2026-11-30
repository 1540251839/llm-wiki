import hashlib
import json
import re
from types import SimpleNamespace

import pytest

from researchwiki import app
from researchwiki.config import load_config
from researchwiki.index.database import Database
from researchwiki.qa.citation_repair import RepairError, _resolve_review_quote
from researchwiki.qa.paper_explanation import explained_sections
from researchwiki.qa.paper_reading import paper_sections, reading_intent, resolve_reading_scope, sections


FACTS = {
    "Token Alignment": "The encoder maps each input token into a shared representation.",
    "Prediction Layer": "The classifier combines the representations to predict the output label.",
}


@pytest.fixture
def reading_library(tmp_path):
    config = load_config(tmp_path)
    config.retrieval["evidence_strategy"] = "A2"  # Wiki claims and original text together
    paper = tmp_path / "Signal Alignment.txt"
    paper.write_text(
        "Signal Alignment: Learning from Documents\nAbstract\nThe paper describes a document model.\n"
        "1 Introduction\nThe goal is to learn document labels.\n2 Methods\n"
        + "\n".join(f"2.{i}\n{k}\n{v}" for i, (k, v) in enumerate(FACTS.items(), 1))
        + "\n3 Experiments\nThe evaluation uses a test partition and reports accuracy.\n"
        "References\n2 Methods\nThe bibliography must not become a mechanism."
    )
    app.ingest(config, paper, quality_mode="basic")
    return config, hashlib.sha256(paper.read_bytes()).hexdigest()


def test_outline_tracks_long_methods_and_exact_slices():
    pages = [
        SimpleNamespace(number=1, text="2\nMethods\n2.1\nEarly Stage\nThe first stage maps tokens.\n"),
        SimpleNamespace(
            number=2,
            text="The same stage continues.\n2.2 Late Stage\nThe final stage pools tokens.\n"
            "3 Experiments\nThe experiment starts here.\n# of posts\n15000\nReferences\n4 Methods\nBad reference.",
        ),
    ]
    rows = [(p.number, p.text[a:b], role, h) for p, a, b, role, h in sections(pages)]
    assert any(p == 2 and body.startswith("The same") and h == "Early Stage" for p, body, _, h in rows)
    assert any(
        body.startswith("The final") and role == "methods" and h == "Late Stage" for _, body, role, h in rows
    )
    assert not any(h == "of posts" for _, _, _, h in rows)
    assert not any("Bad reference" in body for _, body, _, _ in rows)


def test_scope_navigation_and_original_integrity(reading_library):
    config, sid = reading_library
    db = Database(config.db_path)
    try:
        q = "Signal Alignment 这篇论文用了什么方法？"
        plan = {"standalone_question": q, "original_question": q}
        target, ambiguous = resolve_reading_scope(db, plan, None, [])
        assert target["source_id"] == sid and not ambiguous
        rows, outline = paper_sections(config, db, target, "hybrid", limit=1)
        assert outline["required"] == list(FACTS) and len(rows) == 1
        assert paper_sections(config, db, target, "wiki") is None
        question = "这篇论文的方法是什么？"
        pronoun = {"standalone_question": question, "original_question": question}
        assert resolve_reading_scope(db, pronoun, None, []) == (None, True)
        assert resolve_reading_scope(db, pronoun, None, [{"question": q}])[0]["source_id"] == sid
        assert resolve_reading_scope(db, plan, [], [])[0] is None
        (config.root / "raw/papers" / (sid + ".txt")).write_text("Replaced after indexing.")
        assert paper_sections(config, db, target, "raw") is None
    finally:
        db.close()


@pytest.mark.parametrize("strategy", ["A0", "A2"])
@pytest.mark.parametrize("fail_supplement", [False, True])
def test_one_targeted_recheck_preserves_first_fact_and_citation(
    reading_library, monkeypatch, fail_supplement, strategy
):
    config, sid = reading_library
    config.retrieval["evidence_strategy"] = strategy
    generations = []

    class Model:
        enabled = True
        provider = model = "test"

        def __init__(self, _):
            pass

        def generate(self, system, user, **kwargs):
            if "ORIGINALS\n" in user:
                return '{"reviews":[]}'
            generations.append(user)
            if len(generations) == 2 and fail_supplement:
                raise RuntimeError("test unavailable")
            heading = next(h for h in FACTS if "Original section: " + h in user)
            number = int(re.search(r"SOURCE \[(\d+)]", user)[1])
            return json.dumps(
                {"statements": [{"kind": "source_fact", "text": FACTS[heading], "evidence_ids": [number]}]}
            )

    monkeypatch.setattr(app, "LLMClient", Model)
    events = list(app.do_answer_events(config, "这篇论文用了什么方法？", source_ids=[sid], top_k=1))
    result = events[-1]["data"]
    assert len(generations) == 2 and result["paper_reading"]["rechecks"] == 1
    if strategy == "A0":
        assert result["paper_reading"]["wiki_sections"] == []
    assert "Original section: Prediction Layer" in generations[1]
    assert "Original section: Token Alignment" not in generations[1]
    assert result["statements"][0]["text"] == FACTS["Token Alignment"]
    assert result["paper_reading"]["missing_after"] == (["Prediction Layer"] if fail_supplement else [])
    assert result["citations"]["used"] == ([1] if fail_supplement else [1, 2])
    assert "".join(e["data"]["text"] for e in events if e["event"] == "delta") == result["answer"]


def test_coverage_requires_verified_explanation_and_sentence_ids_are_bounded():
    source = {
        "citation_index": 1,
        "retrieval_signals": ["paper_section"],
        "provenance": [{"section": "Encoding"}],
    }
    row = {"text": "Encoding is important.", "evidence_ids": [1], "verification": "model_entailment"}
    assert not explained_sections({"statements": [row], "sources": [source], "checks": []})
    assert _resolve_review_quote({"source": 1, "sentence_ids": [2, 1]}, {1: ["A", "B"]})["quote"] == [
        "B",
        "A",
    ]
    for ids in ([1, 1], [0], [3], [True], [1, 2, 3, 4]):
        with pytest.raises(RepairError):
            _resolve_review_quote({"source": 1, "sentence_ids": ids}, {1: ["A", "B"]})


@pytest.mark.parametrize(
    ("query", "intent"),
    [
        ("详细讲解这篇论文", "detailed"),
        ("这个模块是怎么做的", "module"),
        ("这篇论文效果怎么样", "experiments"),
        ("作者指出什么局限", "limitations"),
        ("能借鉴到我的研究吗", "transfer"),
        ("这篇文章有哪些创新", "methods"),
    ],
)
def test_reading_intents(query, intent):
    assert reading_intent(query) == intent


def test_long_reading_reserves_budget_for_late_sections():
    from researchwiki.qa.context import assemble_context

    rows = []
    for n in range(12):
        title = f"Stage {n + 1}"
        text = ("The encoder maps each input token into a shared representation. " * 32) + str(n)
        span = {
            "source_id": "a" * 64,
            "page_number": n + 1,
            "char_start": 0,
            "char_end": len(text),
            "evidence_text": text,
            "locator": f"page:{n + 1}#chars=0-{len(text)}",
            "section": title,
        }
        rows.append(
            {
                "content": text,
                "retrieval_key": str(n),
                "title": "A Method",
                "evidence_type": "raw_excerpt",
                "section": title,
                "sources": [span],
                "retrieval_signals": ["paper_section"],
            }
        )
    _, included, stats = assemble_context(
        "Explain the method",
        rows,
        {"max_context_chars": 10000, "response_reserve_chars": 1500, "prompt_overhead_chars": 1000},
    )
    assert [r["section"] for r in included] == [r["section"] for r in rows]
    assert stats["used_chars"] <= stats["page_budget_chars"]
    for r in included:
        p = r["context_sources"][0]
        assert p["evidence_text"] == r["content"][p["char_start"] : p["char_end"]]


def test_structured_reading_accepts_only_unambiguous_numeric_citation_strings():
    from researchwiki.qa.augmented import read_statements

    def parse(ids):
        payload = {
            "statements": [{"kind": "source_fact", "text": "A localized statement.", "evidence_ids": ids}]
        }
        return read_statements(json.dumps(payload), numeric_strings=True)[0]["evidence_ids"]

    assert parse(["4", 5]) == [4, 5]
    for value in ("4:S2", "4-6", "04", "0", "[4]", True):
        with pytest.raises(ValueError):
            parse([value])


@pytest.mark.parametrize("question", [
    "分析这篇论文", "帮我分析这篇文章", "总结这篇论文", "介绍一下这篇论文",
    "这篇论文主要讲了什么？", "Analyze this paper", "总结一下",
])
def test_selected_whole_paper_reads_even_when_search_would_miss(reading_library, monkeypatch, question):
    from researchwiki.qa import acquisition
    config, sid = reading_library
    config.retrieval["evidence_strategy"] = "A0"
    config.llm["provider"] = "none"
    trace = []

    def unexpected_search(*args, **kwargs):
        pytest.fail("a bound whole-paper command must read the selected original directly")

    monkeypatch.setattr(acquisition, "retrieve_plan", unexpected_search)
    from contextlib import closing
    with closing(Database(config.db_path)) as db:
        rows = acquisition.acquire_evidence(config, db, question, None, "hybrid", trace.append, source_ids=[sid])
    assert rows and all(row["evidence_type"] == "raw_excerpt" for row in rows)
    assert all(s["source_id"] == sid and s["source_hash_verified"] for row in rows for s in row["sources"])
    outline = next(stage for stage in trace if stage["stage"] == "paper_reading")
    assert outline["intent"] == "detailed" and outline["wiki_sections"] == []
    assert {"Introduction", "Token Alignment", "Prediction Layer", "Experiments"} <= {r["section"] for r in rows}
    assert not any("bibliography must not" in r["content"] for r in rows)
    result = app.do_ask_with_metadata(config, question, source_ids=[sid])
    assert result["mode"] == "local_evidence" and result["sources"], result


def test_whole_paper_with_no_recognized_methods_reads_verified_body(tmp_path):
    from researchwiki.qa import acquisition
    config = load_config(tmp_path)
    config.retrieval["evidence_strategy"] = "A0"
    config.llm["provider"] = "none"
    path = tmp_path / "unusual.txt"
    path.write_text("An Unusual Paper on Text\n\nAbstract\nThis study examines text representations.\n"
                    "1 Introduction\nWe examine robust sentiment prediction.\n"
                    "2 A Special Design\nWe encode the text and classify its aspect.\n"
                    "3 Conclusion\nThe evaluation supports the proposed approach.\n"
                    "References\nBibliography only: do not include this text.\n")
    sid = hashlib.sha256(path.read_bytes()).hexdigest()
    app.ingest(config, path, quality_mode="basic")
    trace = []
    from contextlib import closing
    with closing(Database(config.db_path)) as db:
        rows = acquisition.acquire_evidence(config, db, "分析这篇论文", None, "raw", trace.append, source_ids=[sid])
    assert rows and any("sentiment prediction" in r["content"] for r in rows)
    assert any("We encode the text and classify its aspect." in r["content"] for r in rows)
    assert any("evaluation supports" in r["content"] for r in rows)
    outline = next(t for t in trace if t["stage"] == "paper_reading")
    assert not any("Bibliography only" in r["content"] for r in rows)
    assert "methods" not in outline["section_roles"].values()


def test_whole_paper_missing_source_stays_ambiguous_or_unavailable(reading_library):
    from researchwiki.qa.acquisition import acquire_evidence
    config, sid = reading_library
    config.retrieval["evidence_strategy"] = "A0"
    config.llm["provider"] = "none"
    from contextlib import closing
    with closing(Database(config.db_path)) as db:
        trace = []
        assert not acquire_evidence(config, db, "分析这篇论文", None, "hybrid", trace.append)
        assert any(t["stage"] == "paper_clarification" for t in trace)
        (config.root / "raw/papers" / (sid + ".txt")).write_text("Changed original")
        assert not acquire_evidence(config, db, "分析这篇论文", None, "hybrid", source_ids=[sid])
