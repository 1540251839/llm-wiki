"""Controlled Wiki routing and facet-coverage experiments, using isolated original files."""
import hashlib
import json
from contextlib import closing
from unittest.mock import patch

import pytest

from researchwiki.app import ingest
from researchwiki.config import load_config
from researchwiki.index.database import Database
from researchwiki.qa.evidence_needs import coverage_selection
from researchwiki.qa.query import plan_question
from researchwiki.qa.retrieval import retrieve_plan


TITLE = "Reliable Training for Annotations"
FACT = "We use downweighting for mislabeled examples."
DISTRACTOR = "The annotators were native speakers."
GUIDE = "We use GateNet for learning a threshold."


class Extraction:
    enabled = True

    def structured(self, *_args, **_kwargs):
        return {"title": TITLE, "methods": [{"name": "GateNet"}],
                "claims": [{"statement": s, "claim_type": "method",
                            "entities": ([{"type": "method", "name": "GateNet"}] if s == GUIDE else []),
                            "evidence": {"quote": s}} for s in (FACT, DISTRACTOR, GUIDE)]}


def import_paper(config, name, text, model=None):
    src = config.root / (name + ".txt")
    src.write_text(name + "\nAbstract: We study data annotation.\n1. Method\n" + text, encoding="utf-8")
    result = ingest(config, src, quality_mode="standard" if model else "basic", llm_client=model)
    assert result["status"] == "indexed"
    return hashlib.sha256(src.read_bytes()).hexdigest()


@pytest.fixture
def library(tmp_path):
    config = load_config(tmp_path)
    config.retrieval["evidence_candidate_budget"] = 8
    config.retrieval["expansion"] = {"parent": False, "neighbors": 0}
    primary = import_paper(config, TITLE, "\n".join([FACT, DISTRACTOR, GUIDE]), Extraction())
    secondary = import_paper(config, "Operating Points under Drift", "GateNet sensitivity rises under drift.")
    with closing(Database(config.db_path)) as db:
        yield config, db, primary, secondary


def run(config, db, q, strategy, *, ids=None, scope="hybrid", k=4):
    plan, trace = plan_question(q), []
    hits = retrieve_plan(config, db, plan, k, scope, ids, trace.append, strategy=strategy)
    return hits, plan, next(e for e in trace if e["stage"] == "retrieval_strategy")


def owners(rows):
    return {s["source_id"] for r in rows for s in r["sources"]}


def test_paper_title_cannot_give_two_claims_the_same_score(library):
    config, db, primary, _ = library
    question = TITLE + " 如何对错标样本降权？"
    rows, _, _ = run(config, db, question, "A3", scope="wiki")
    assert owners(rows) == {primary}
    assert rows[0]["content"] == FACT
    assert rows[0]["ranking_details"]["claim_features"]["body_hits"] >= 2
    assert DISTRACTOR not in {r["content"] for r in rows}


def test_independent_original_survives_incomplete_wiki_and_can_be_ablated(library):
    config, db, primary, secondary = library
    rows, _, trace = run(config, db, "GateNet", "A4", k=8)
    assert owners(rows) == {primary, secondary}
    by_source = {r["sources"][0]["source_id"]: r for r in rows if r["evidence_type"] == "raw_excerpt"}
    assert set(by_source[primary]["retrieval_signals"]) == {"original_text", "wiki_guided"}
    assert by_source[secondary]["retrieval_signals"] == ["original_text"]
    assert all(s["source_hash_verified"] for r in rows for s in r["sources"])
    assert trace["guided_sources"] == [primary]
    only_guided, _, ablated = run(config, db, "GateNet", "A5-no-independent", k=8)
    assert owners(only_guided) == {primary}
    assert "raw_queries" not in ablated["channels"]
    scoped, _, trace = run(config, db, "GateNet", "A4", ids=[secondary])
    assert owners(scoped) == {secondary} and not trace["guided_sources"]


def test_guided_query_uses_wiki_alias_but_only_originals_are_citable(library):
    config, db, primary, _ = library
    path = config.wiki_root / "manifest.json"
    manifest = json.loads(path.read_text())
    method = next(p for p in manifest["pages"] if p["title"] == "GateNet")
    method["aliases"].append("CuratedSynonym")
    path.write_text(json.dumps(manifest))
    with patch.object(db, "search_source_chunks", wraps=db.search_source_chunks) as recall:
        hits, _, trace = run(config, db, "GateNet", "A4", ids=[primary])
    targeted = [c for c in recall.call_args_list if "CuratedSynonym" in c.args[0]]
    assert len(targeted) == 1 and targeted[0].kwargs["source_id"] == primary
    assert trace["channels"]["wiki_guided_queries"] == 1
    assert all("CuratedSynonym" not in r["content"] for r in hits)
    raw_path = config.root / "raw" / "papers" / (primary + ".txt")
    raw_path.write_text(raw_path.read_text() + "Changed.")
    assert not run(config, db, "GateNet", "A5", ids=[primary])[0]


def test_scope_and_baseline_channels_remain_hard(library):
    config, db, primary, _ = library
    with patch("researchwiki.retrieval.search.search", side_effect=AssertionError("Wiki read")):
        rows, _, _ = run(config, db, "GateNet", "A0", ids=[primary])
        assert rows and {r["evidence_type"] for r in rows} == {"raw_excerpt"}
    with patch.object(db, "search_source_chunks", side_effect=AssertionError("Original read")):
        rows, _, _ = run(config, db, "GateNet", "A1", ids=[primary])
        assert rows and {r["evidence_type"] for r in rows} == {"supported_claim"}
        rows, _, _ = run(config, db, "Why does GateNet work?", "A5", scope="wiki")
        assert all(r["evidence_type"] == "supported_claim" for r in rows)
        assert not run(config, db, "Why does GateNet work?", "A5", ids=[])[0]


def source_row(sid, key, text, section="Method"):
    return {"retrieval_key": key, "title": "GateNet", "section": section,
            "sources": [{"source_id": sid, "source_hash_verified": True, "evidence_text": text}]}


def test_direct_coverage_requires_own_grounded_predicate_for_each_paper():
    plan = plan_question("What method does GateNet use and why?")
    rows = [source_row("A", "m", "We use GateNet to filter uncertain labels."),
            source_row("B", "related", "Prior work suggests GateNet improves because it filters labels.", "Related work"),
            source_row("A", "cause", "We attribute GateNet gains to more consistent labels."),
            source_row("B", "unverified", "We use GateNet because it is accurate.")]
    rows[-1]["sources"][0]["source_hash_verified"] = False
    hits, slots = coverage_selection(plan, rows, 2, ["A", "B"])
    assert {r["retrieval_key"] for r in hits} == {"m", "cause"}
    assert {(s["source_id"], s["need"], s["status"]) for s in slots} == {
        ("A", "method", "direct"), ("A", "cause", "direct"),
        ("B", "method", "missing"), ("B", "cause", "missing")}


def test_only_one_targeted_retry_recovers_real_original_within_scope(tmp_path):
    config = load_config(tmp_path)
    config.retrieval["evidence_candidate_budget"] = 4
    config.retrieval["expansion"] = {"enabled": False}
    sentence = "GateNet performs better because GateNet filters mislabeled examples."
    first = import_paper(config, "Smoothing under Label Corruption", sentence)
    second = import_paper(config, "Other Smoothing Experiments", sentence)
    with closing(Database(config.db_path)) as db:
        original = db.search_source_chunks
        def only_targeted(query, **options):
            if not query.startswith("because attribute"):
                return []
            # Simulate a bad adapter returning an out-of-scope candidate too.
            return original("GateNet", source_id=first) + original("GateNet", source_id=second)
        with patch.object(db, "search_source_chunks", side_effect=only_targeted):
            rows, plan, trace = run(config, db, "Why GateNet?", "A5", ids=[first])
            assert owners(rows) == {first} and rows[0]["verification_status"] == "raw_excerpt"
            assert trace["retry_count"] == 1 and trace["candidates_ranked"] <= 4
            assert plan["evidence_needs"][0]["status"] == "direct"
            assert not run(config, db, "Why GateNet?", "A5-no-retry", ids=[first])[0]
            empty, _, untargeted = run(config, db, "Why GateNet?", "A5-untargeted", ids=[first])
            assert not empty and untargeted["retry_count"] == 1


def test_counted_units_and_citations_are_tracked_separately():
    plan = plan_question("基准 ProbeNet 有多少项功能测试，多少个类别？")
    samples = source_row("p", "samples", "ProbeNet achieved 93 F1 in the classification tests.")
    tests = source_row("p", "tests", "ProbeNet comprises 22 functional tests.")
    categories = source_row("p", "categories", "ProbeNet covers 7 classes.")
    _, needs = coverage_selection(plan, [samples, tests], 2, ["p"])
    assert {item["need"]: item["status"] for item in needs} == {"count_tests": "direct", "count_classes": "missing"}
    _, needs = coverage_selection(plan, [samples, tests, categories], 2, ["p"])
    assert {item["need"]: item["evidence_keys"] for item in needs} == {
        "count_tests": ["tests"], "count_classes": ["categories"]}


def test_stale_auto_claims_cannot_enter_answers_prior_to_recompile(library):
    config, db, primary, _ = library
    path = config.wiki_root / "manifest.json"
    manifest = json.loads(path.read_text())
    for page in manifest["pages"]:
        for claim in page.get("claims", []):
            claim["verification"]["verifier_version"] = "source-claims-v2"
            if claim["statement"] == GUIDE:
                claim["verification"]["method"] = "human_review"
    path.write_text(json.dumps(manifest))
    rows, _, _ = run(config, db, "GateNet Reliable Training for Annotations", "A2", ids=[primary], scope="wiki")
    assert {r["content"] for r in rows} == {GUIDE}


def test_hybrid_channel_scores_are_comparable_after_claim_scoring():
    from researchwiki.qa.evidence_strategy import calibrate_channel_ranks

    claims = [{"normalized_retrieval_score": 0.57}, {"normalized_retrieval_score": 0.13}]
    originals = [{"normalized_retrieval_score": 0.98}, {"normalized_retrieval_score": 0.96}]
    for channel in (claims, originals):
        calibrate_channel_ranks(channel, 60)
    assert claims[0]["normalized_retrieval_score"] == originals[0]["normalized_retrieval_score"] == 1
    assert claims[1]["normalized_retrieval_score"] == originals[1]["normalized_retrieval_score"] < 1
    assert claims[0]["within_channel_score"] == 0.57 and originals[0]["within_channel_score"] == 0.98


def test_default_a2_preserves_old_depth_and_fixed_budget_is_explicit(library):
    config, db, _, _ = library
    config.retrieval["evidence_candidate_budget"] = load_config(config.root).retrieval["evidence_candidate_budget"]
    assert config.retrieval["evidence_candidate_budget"] == "auto"
    _, _, legacy = run(config, db, "GateNet", "A2", k=2)
    assert legacy["candidate_budget"] == 0 and legacy["candidates_ranked"] <= 2
    for strategy in ("A3", "A4", "A5-no-retry"):
        _, _, enhanced = run(config, db, "GateNet", strategy, k=2)
        assert enhanced["candidate_budget"] == 40
    config.retrieval["evidence_candidate_budget"] = 40
    _, _, fixed = run(config, db, "GateNet", "A2", k=2)
    assert fixed["candidate_budget"] == 40 and fixed["candidates_ranked"] > 2
