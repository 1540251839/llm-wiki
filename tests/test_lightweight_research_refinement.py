import json

from researchwiki.config import load_config
from researchwiki.qa import augmented
from researchwiki.qa.research_revision import missing_slots, repair_missing_facets
from researchwiki.research.coverage import gap_target
from researchwiki.research.runtime import ResearchRun
from test_deep_research import library


def test_gap_target_skips_attempted_paper_and_facet():
    tasks = [{"id": 1, "catalog": {"P1": ("a", "A"), "P2": ("b", "B")}, "query": "encoder"}]
    outcomes = [{"evidence_ids": []}]
    assert gap_target(tasks, outcomes, ["a", "b"], [], [])[1] == "P1"
    assert gap_target(tasks, outcomes, ["a", "b"], [], [], excluded={("a", "paper")})[1] == "P2"
    assert gap_target(tasks, outcomes, ["a", "b"], [], [],
                      excluded={("a", "paper"), ("b", "paper")}) is None


def test_refinement_reserves_final_budget_without_changing_total(tmp_path):
    run = ResearchRun(load_config(tmp_path), max_requests=8)
    run.final_reserve = 4
    run.allocate_workers([{"id": 1}, {"id": 2}])
    assert run.decisions == {1: 1, 2: 1}
    assert run.max_requests == 8


def sample():
    sources = [{"citation_index": 2, "retrieval_key": "b", "title": "Study B",
                "provenance": [{"source_id": "b", "source_hash_verified": True,
                                "evidence_text": "We split the data into 80% for training and 20% for testing."}]}]
    needs = [{"source_id": "b", "need": "conditions", "label": "实验条件",
              "status": "direct", "evidence_keys": ["b"]}]
    return sources, needs


def test_only_direct_packed_facets_are_repairable():
    sources, needs = sample()
    assert missing_slots(needs, sources, [], [])[0]["references"] == [2]
    assert not missing_slots([{**needs[0], "status": "background"}], sources, [], [])
    assert not missing_slots(needs, [], [], [])
    assert not missing_slots(needs, sources, [{
        "kind": "source_fact", "verification": "model_entailment",
        "text": "We split the data into 80% for training and 20% for testing.", "evidence_ids": [2]
    }], [])


def test_supplement_uses_same_citation_and_independent_review(monkeypatch):
    sources, needs = sample()
    candidate = {"kind": "source_fact", "text": "Study B split the data into 80% for training and 20% for testing.",
                 "evidence_ids": [2]}

    class Model:
        def generate(self, *args, **kwargs):
            assert kwargs["max_output_tokens"] == 900
            return json.dumps({"statements": [candidate, {**candidate, "evidence_ids": [999]}]})

    def review(question, rows, included, refs, stats, options, model):
        assert len(rows) == 1 and rows[0]["evidence_ids"] == [2]
        assert not options["research_revision"] and not options["citation_repair_attempts"]
        assert refs == sources
        yield {"event": "result", "data": {
            "statements": [{**candidate, "verification": "model_entailment"}],
            "checks": [{"statement": candidate["text"], "citation_indices": [2]}],
        }}

    monkeypatch.setattr(augmented, "organize_answer", review)
    original = [{"kind": "source_fact", "text": "Study A uses an encoder.", "evidence_ids": [1]}]
    rows, checks, audit = repair_missing_facets(
        "Compare the experimental conditions", original, [], [{"citation_index": 2}], sources,
        {"max_context_chars": 48000, "response_reserve_chars": 6000}, {"evidence_needs": needs}, Model()
    )
    assert len(original) == 1
    assert rows[0]["evidence_ids"] == [2] and checks[0]["citation_indices"] == [2]
    assert audit["status"] == "accepted" and audit["added"] == 1


def test_unverified_supplement_does_not_replace_original(monkeypatch):
    sources, needs = sample()

    class Model:
        def generate(self, *args, **kwargs):
            return json.dumps({"statements": [{"kind": "source_fact",
                "text": "Study B split the data into 80% for training.", "evidence_ids": [2]}]})

    def review(*args):
        yield {"event": "result", "data": {"statements": [], "checks": []}}

    monkeypatch.setattr(augmented, "organize_answer", review)
    rows, checks, audit = repair_missing_facets(
        "Compare the experimental conditions", [], [], [{"citation_index": 2}], sources,
        {"max_context_chars": 48000, "response_reserve_chars": 6000}, {"evidence_needs": needs}, Model()
    )
    assert not rows and not checks and audit["status"] == "no_supported_additions"


def test_selected_multi_paper_refinement_is_bounded(library):
    from researchwiki.research.supervisor import run_analysis

    cfg, ids = library
    run = ResearchRun(cfg, max_tools=3)
    result = run_analysis(cfg, run, "Compare methods and experimental conditions", source_ids=ids)
    assert result["research_plan"]["refinement"]
    assert len(result["research_plan"].get("followups", [])) <= 2
    assert result["research_usage"]["tool_calls"] <= 3
    assert set(result["research_plan"]["source_ids"]) == set(ids)
    cfg.qa["research_refinement"] = False
    old = run_analysis(cfg, ResearchRun(cfg), "Compare methods and experimental conditions", source_ids=ids)
    assert not old["research_plan"]["refinement"]
