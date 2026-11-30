"""A6 keeps original passages, and precise questions do not become synthesis."""
import hashlib
import json
from contextlib import closing

from researchwiki.app import ingest
from researchwiki.config import load_config
from researchwiki.index.database import Database
from researchwiki.qa.concise import verify_concise
from researchwiki.qa.evidence_strategy import preserve_original_evidence
from researchwiki.qa.query import knowledge_route, plan_question
from researchwiki.qa.retrieval import retrieve_plan
from researchwiki.retrieval.ranking import rank_evidence


def _item(key, score, start, end=None):
    end = start + 20 if end is None else end
    return {"retrieval_key": key, "evidence_type": "raw_excerpt", "ranking_score": score,
            "sources": [{"source_id": "s", "page_number": 1, "char_start": start, "char_end": end}]}


def test_protect_top3_keeps_the_original_prefix():
    base = [_item("a", 0.9, 0), _item("b", 0.8, 40), _item("c", 0.7, 80), _item("d", 0.2, 120)]
    supplement = [_item("new", 0.99, 200)]
    kept = preserve_original_evidence(base, supplement, 5, "protect_top3")
    assert [item["retrieval_key"] for item in kept[:3]] == ["a", "b", "c"]
    assert kept[3]["retrieval_key"] == "new"


def test_extend_appends_without_replacing_and_fuse_can_reorder():
    base = [_item("a", 0.4, 0), _item("b", 0.3, 40)]
    supplement = [_item("new", 0.9, 80)]
    extended = preserve_original_evidence(base, supplement, 2, "extend")
    assert [item["retrieval_key"] for item in extended] == ["a", "b", "new"]
    fused = preserve_original_evidence(base, supplement, 2, "fuse")
    assert fused[0]["retrieval_key"] == "new"
    assert all(item["evidence_type"] == "raw_excerpt" for item in fused)


def test_overlapping_span_is_not_added_twice():
    base = [_item("a", 0.5, 0, 100)]
    duplicate = [_item("b", 0.9, 10, 90)]
    assert preserve_original_evidence(base, duplicate, 5, "extend") == base


def test_type_quota_can_be_disabled_without_changing_the_default():
    raw = {"evidence_type": "raw_excerpt", "normalized_retrieval_score": 0.9, "sources": [{"source_hash_verified": True}],
           "retrieval_key": "raw"}
    claim = {"evidence_type": "supported_claim", "normalized_retrieval_score": 0.1, "sources": [{"source_hash_verified": True}],
             "retrieval_key": "claim"}
    config = {"ranking": {"wiki_boost": 0.05, "mmr_lambda": 1}, "rerank": {"enabled": False}}
    legacy, _ = rank_evidence("q", [raw], 2, config)
    # The legacy quota only swaps when the other type exists in the pool.
    mixed, _ = rank_evidence("q", [raw, claim], 1, config, allow_type_quota=False, apply_wiki_boost=False)
    assert legacy[0]["retrieval_key"] == "raw"
    assert mixed[0]["retrieval_key"] == "raw"
    assert mixed[0]["ranking_details"]["wiki_boost"] == 0


def test_precise_questions_stay_on_raw_text():
    per_paper = knowledge_route("比较这几篇论文各自的样本量")
    assert per_paper["path"] == "raw" and per_paper["knowledge_use"] == "precise_fact"
    baseline = knowledge_route("What baseline model is used?")
    assert baseline["path"] == "raw"
    assert knowledge_route("What is the size of the parallel corpus used to train the model constraints?")["path"] == "raw"
    assert knowledge_route("what debates dataset was used?")["path"] == "raw"
    assert knowledge_route("How does enforcing agreement between parse trees work across different languages?")["path"] == "wiki_first"
    explicit = knowledge_route("What is a method?", evidence_scope="wiki")
    assert explicit["locked"] is True and explicit["path"] == "wiki_first"
    historical = knowledge_route("compare the methods", explicit_strategy="A4")
    assert historical["locked"] is True and historical["strategy"] == "A4"
    synthesis = knowledge_route("Compare the methods and their limitations")
    assert synthesis["path"] == "collaborative"
    assert knowledge_route("请介绍一下")["path"] == "raw"


def test_supported_core_survives_an_unsupported_explanation():
    sources = [{"citation_index": 1, "wiki_excerpt": "The corpus contains 1500 sentences.",
                "provenance": [{"quote": "The corpus contains 1500 sentences."}]}]
    checked = verify_concise({"answer": "1500 sentences", "explanation": "This was measured on another corpus.",
                              "evidence_ids": [1], "status": "answered"}, sources)
    assert checked["answer"] == "1500 sentences"
    assert checked["explanation"] == ""
    assert checked["concise_status"] == "explanation_removed"
    rejected = verify_concise({"answer": "9000 sentences", "evidence_ids": [1], "status": "answered"}, sources)
    assert rejected["answer"] == "Unanswerable" and rejected["reason"] == "core_not_in_evidence"


class Extraction:
    enabled = True

    def structured(self, *_args, **_kwargs):
        return {"title": "Reliable Training for Annotations", "methods": [{"name": "GateNet"}],
                "claims": [{"statement": "We use GateNet for learning a threshold.", "claim_type": "method",
                            "entities": [{"type": "method", "name": "GateNet"}],
                            "evidence": {"quote": "We use GateNet for learning a threshold."}}]}


def test_a6_does_not_let_a_claim_replace_original_text(tmp_path):
    config = load_config(tmp_path)
    config.retrieval["expansion"] = {"parent": False, "neighbors": 0}
    source = config.root / "paper.txt"
    source.write_text("Reliable Training for Annotations\nAbstract: We study data annotation.\n1. Method\n"
                      "We use GateNet for learning a threshold.\nWe use downweighting for mislabeled examples.\n",
                      encoding="utf-8")
    ingest(config, source, quality_mode="standard", llm_client=Extraction())
    source_id = hashlib.sha256(source.read_bytes()).hexdigest()
    with closing(Database(config.db_path)) as db:
        plan = plan_question("GateNet")
        raw = retrieve_plan(config, db, plan, 3, "raw", [source_id], strategy="A2")
        kept = retrieve_plan(config, db, plan, 3, "hybrid", [source_id], strategy="A6")
    assert raw and all(item["evidence_type"] == "raw_excerpt" for item in kept)
    assert [item["retrieval_key"] for item in kept[:len(raw)]] == [item["retrieval_key"] for item in raw]
    manifest = json.loads((config.wiki_root / "manifest.json").read_text(encoding="utf-8"))
    assert any(page["type"] == "paper" for page in manifest["pages"])
