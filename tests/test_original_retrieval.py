"""Original-text question answering (A0): no Wiki in retrieval, BGE services behind the existing endpoints."""
import hashlib
import json
import urllib.error
from contextlib import closing

import pytest

from researchwiki.app import ingest
from researchwiki.config import load_config
from researchwiki.extraction.prompts import QA_PAPER_EVIDENCE
from researchwiki.index.database import Database
from researchwiki.qa import acquisition
from researchwiki.qa.acquisition import acquire_evidence
from researchwiki.qa.engine import answer_events
from researchwiki.qa.evidence_strategy import relevance_gate
from researchwiki.qa.query import plan_question
from researchwiki.qa.retrieval import drop_repeated_text, retrieve_plan
from researchwiki.retrieval.ranking import rank_evidence
from researchwiki.retrieval.vector import EmbeddingClient

TITLE = "Reliable Training for Annotations"
FACT = "We use downweighting for mislabeled examples in every training batch."
GUIDE = "We use GateNet for learning a threshold over annotator agreement."
NEUTRAL = " ".join(["Quartz zebra umbrella violin meadow lantern harbor."] * 6)
FILLER = " ".join("Section %d discusses corpus statistics and annotation logistics in general terms." % n for n in range(1, 11))
LOCAL = "http://127.0.0.1:8766/v1"


class Reply:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self, _limit):
        return json.dumps(self.payload).encode("utf-8")


class Grader:
    """A chat model that grades a passage 3 when it contains the keyword, else 0."""
    enabled = True
    last_response_meta = {"usage": {}}

    def __init__(self, keyword):
        self.keyword = keyword

    def generate(self, system, user, temperature=0, json_mode=False, max_output_tokens=None):
        passages = user.split("Passages:\n", 1)[1].split("\n")
        return json.dumps({"grades": {str(n): 3 if self.keyword in text else 0 for n, text in enumerate(passages, 1)}})


class Extraction:
    enabled = True

    def structured(self, *_args, **_kwargs):
        return {"title": TITLE, "methods": [{"name": "GateNet"}],
                "claims": [{"statement": text, "claim_type": "method",
                            "entities": ([{"type": "method", "name": "GateNet"}] if text == GUIDE else []),
                            "evidence": {"quote": text}} for text in (FACT, GUIDE)]}


def _import(config, name, body, model=None):
    path = config.root / (name + ".txt")
    path.write_text(name + "\nAbstract: We study data annotation.\n1. Method\n" + body, encoding="utf-8")
    assert ingest(config, path, quality_mode="standard" if model else "basic", llm_client=model)["status"] == "indexed"
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def library(tmp_path):
    config = load_config(tmp_path)
    config.retrieval["expansion"] = {"parent": False, "neighbors": 0}
    config.retrieval["chunking"] = {"max_chars": 220, "overlap_chars": 0, "strategy": "legacy"}
    primary = _import(config, TITLE, "\n\n".join([FILLER, NEUTRAL, FACT, NEUTRAL, GUIDE, NEUTRAL]), Extraction())
    with closing(Database(config.db_path)) as db:
        yield config, db, primary


def _candidate(key, text, retrieval, source="s"):
    return {"retrieval_key": key, "content": text, "evidence_type": "raw_excerpt", "normalized_retrieval_score": retrieval,
            "sources": [{"source_id": source, "page_number": 1, "char_start": 0, "char_end": 9,
                         "source_hash_verified": True}]}


def _keys(rows):
    return [row["retrieval_key"] for row in rows]


def test_a_local_embedding_service_needs_no_key(monkeypatch):
    for name in ("EMBEDDING_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    sent = {}

    def serve(request, timeout):
        sent.update(url=request.full_url, headers=dict(request.header_items()))
        return Reply({"data": [{"index": 0, "embedding": [0.1, 0.2]}]})

    monkeypatch.setattr("urllib.request.urlopen", serve)
    client = EmbeddingClient({"enabled": True, "provider": "local", "base_url": LOCAL, "model": "BAAI/bge-m3"})
    assert client.available and client.embed(["q"]) == [[0.1, 0.2]]
    assert sent["url"] == LOCAL + "/embeddings" and "Authorization" not in sent["headers"]
    assert not EmbeddingClient({"enabled": True, "provider": "openai"}).available


def test_the_http_reranker_grades_the_matched_passage_and_falls_back_with_a_reason(monkeypatch):
    sent = []

    def serve(request, timeout):
        sent.append(json.loads(request.data))
        return Reply({"results": [{"index": 1, "relevance_score": 0.9}, {"index": 0, "relevance_score": 0.1}]})

    monkeypatch.setattr("urllib.request.urlopen", serve)
    settings = {"rerank": {"enabled": True, "base_url": LOCAL, "model": "BAAI/bge-reranker-v2-m3"},
                "ranking": {"mmr_lambda": 1}}
    first = _candidate("first", "Corpus statistics.", 1.0)
    parent = {**_candidate("second", "A long parent window.", 0.5), "matched_child": {"content": "A threshold is learned."}}
    ranked, stats = rank_evidence("How is the threshold learned?", [first, parent], 2, settings)
    assert _keys(ranked) == ["second", "first"] and ranked[0]["ranking_details"]["rerank"] == 0.9
    assert stats["rerank_status"] == "applied" and stats["reranker"] == "http:BAAI/bge-reranker-v2-m3"
    assert sent[0]["documents"] == ["Corpus statistics.", "A threshold is learned."]

    for failure, kind in ((urllib.error.URLError(ConnectionRefusedError(61, "refused")), "unreachable"),
                          (TimeoutError("timed out"), "timeout"),
                          (urllib.error.HTTPError(LOCAL, 503, "busy", {}, None), "http_503")):
        def fail(request, timeout, failure=failure):
            raise failure
        monkeypatch.setattr("urllib.request.urlopen", fail)
        ranked, stats = rank_evidence("q", [first, parent], 2, settings)
        assert stats["rerank_status"] == "unavailable_fallback" and stats["rerank_error"] == kind
        assert _keys(ranked) == ["first", "second"] and "8766" not in json.dumps(stats)


def _scored(key, score):
    return {"retrieval_key": key, "ranking_details": {"rerank": score}}


def test_the_relevance_gate_drops_only_judged_irrelevant_passages_and_keeps_three():
    rows = [_scored("a", 0.9), _scored("b", 0.01), _scored("c", 0.5), _scored("d", 0.02), _scored("e", 0.3)]
    kept, stage = relevance_gate(rows, 0.1)
    assert _keys(kept) == ["a", "c", "e"] and stage["dropped"] == 2 and stage["dropped_scores"] == [0.01, 0.02]
    assert _keys(relevance_gate(rows, 0.6)[0]) == ["a", "b", "c"]
    assert relevance_gate(rows, 0) == (rows, None)
    unscored = [_scored("a", None), _scored("b", 0.0)]
    kept, stage = relevance_gate(unscored, 0.1)
    assert kept == unscored and stage["status"] == "skipped"


def test_repeated_text_is_one_passage_within_a_paper_and_two_across_papers():
    text = "We train   for 10 epochs."
    rows = [{**_candidate("a1", text, 1.0, "paper-a"), "retrieval_key": "a1"},
            {**_candidate("a2", text.upper(), 0.9, "paper-a"), "retrieval_key": "a2"},
            {**_candidate("b1", text, 0.8, "paper-b"), "retrieval_key": "b1"},
            {**_candidate("c1", text, 0.7, "paper-a"), "evidence_type": "supported_claim"}]
    kept, removed = drop_repeated_text(rows)
    assert _keys(kept) == ["a1", "b1", "c1"] and removed == 1


def test_original_text_retrieval_plans_without_wiki_aliases(library, monkeypatch):
    config, db, primary = library
    assert db.conn.execute("SELECT COUNT(*) FROM aliases").fetchone()[0]
    seen = []
    original = acquisition.plan_question

    def record(question, **options):
        seen.append(list(options["aliases"]))
        return original(question, **options)

    monkeypatch.setattr(acquisition, "plan_question", record)
    config.retrieval["evidence_strategy"] = "A2"
    mixed = acquire_evidence(config, db, "GateNet threshold", 5, "hybrid", source_ids=[primary])
    config.retrieval["evidence_strategy"] = "A0"
    trace = []
    rows = acquire_evidence(config, db, "GateNet threshold", 5, "hybrid", trace.append, source_ids=[primary])
    assert seen[0] and seen[1] == []
    assert "supported_claim" in {row["evidence_type"] for row in mixed}
    assert rows and {row["evidence_type"] for row in rows} == {"raw_excerpt"}
    assert [event["strategy"] for event in trace if event["stage"] == "retrieval_strategy"] == ["A0"]
    wiki = acquire_evidence(config, db, "GateNet threshold", 5, "wiki", source_ids=[primary])
    assert wiki and {row["evidence_type"] for row in wiki} == {"supported_claim"}


def test_a_question_that_only_names_the_paper_still_reads_that_paper(library):
    config, db, primary = library
    rows = retrieve_plan(config, db, plan_question("What is " + TITLE + "?"), 3, "raw", None, strategy="A0")
    assert rows and {span["source_id"] for row in rows for span in row["sources"]} == {primary}


def test_scoped_passages_carry_the_rerank_judgement_and_the_gate_uses_it(library):
    config, db, primary = library
    config.retrieval.update(evidence_strategy="A0", rerank={"enabled": True, "provider": "llm",
                                                            "_client": Grader("downweighting")})
    question = "How are mislabeled annotation examples downweighted?"
    plan = plan_question(question)
    plan["queries"] = [plan["queries"][0], "mislabeled downweighting annotation logistics"]
    trace = []
    rows = retrieve_plan(config, db, plan, 5, "raw", [primary], trace.append)
    assert len(rows) >= 4 and FACT in rows[0]["content"]
    assert all(row["ranking_details"]["rerank"] in (0.0, 1.0) for row in rows)
    statuses = [(event.get("scope"), event["rerank_status"]) for event in trace
                if event["stage"] == "rerank" and "rerank_status" in event]
    assert statuses == [(None, "deferred"), (None, "deferred"), ("merged_queries", "applied")]
    config.qa["evidence_min_relevance"] = 0.5
    trace = []
    gated = acquire_evidence(config, db, question, 5, "hybrid", trace.append, source_ids=[primary])
    stage = next(event for event in trace if event["stage"] == "evidence_relevance")
    assert stage["status"] == "completed" and len(gated) == 3 and stage["dropped"] == len(rows) - 3


class Writer:
    enabled = True

    def __init__(self):
        self.calls = []

    def generate(self, system, user, temperature=0.2, json_mode=False, **_):
        self.calls.append((system, user))
        return "The authors downweight mislabeled examples in every batch [1]."


def test_the_original_text_answer_prompt_asks_for_relevance_coverage_and_attribution(library):
    config, db, primary = library
    rows = retrieve_plan(config, db, plan_question("downweighting mislabeled"), 3, "raw", [primary], strategy="A0")
    for strategy, expected in (("A0", True), ("A2", False)):
        writer = Writer()
        events = list(answer_events("How are mislabeled examples handled?", rows, writer,
                                    {"answer_policy": "grounded", "evidence_strategy": strategy, "wiki_language": "en"}))
        system, user = writer.calls[0]
        assert (QA_PAPER_EVIDENCE in system) is expected
        assert ("Original section:" in user) is (expected and any(row.get("section") for row in rows))
        assert events[-1]["event"] == "result"


def test_a_count_needs_its_numbers_in_one_cited_sentence_and_a_score_keeps_the_strict_check():
    from researchwiki.qa.verification import statement_support
    quote = ["The Flickr30K dataset is a collection of over 30,000 images with 5 crowdsourced descriptions each."]
    assert statement_support("Flickr30K holds over 30,000 images, each with 5 descriptions.", quote)[:2] == ("partial", "matched")
    assert statement_support("Flickr30K holds 40,000 images.", quote)[0] == "conflict"
    assert statement_support("The captioner reaches 30,000 accuracy.", quote)[1] == "unconfirmed"


def test_every_sentence_of_a_statement_is_checked_against_its_evidence_ids():
    from researchwiki.qa.augmented import checked_rows
    text = "The restaurant training set has 3041 English sentences. It is a subset of the Ganu et al. dataset."
    source = {"citation_index": 1, "title": "SemEval-2014", "retrieval_signals": [],
              "provenance": [{"source_id": "s", "page_number": 2, "char_start": 0, "char_end": len(text),
                              "evidence_text": text, "source_hash_verified": True}]}
    row = {"text": "The restaurant training set has 3041 English sentences；it is a subset of the Ganu et al. dataset.",
           "evidence_ids": [1], "kind": "source_fact"}
    checks = checked_rows(row, [source])
    assert len(checks) == 2 and all(check["source_located"] and check["citation_indices"] == [1] for check in checks)


def test_the_relevance_threshold_is_validated(tmp_path):
    (tmp_path / "config.yaml").write_text("qa:\n  evidence_min_relevance: 2\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_config(tmp_path)
    (tmp_path / "config.yaml").write_text("qa:\n  evidence_min_relevance: 0.2\n", encoding="utf-8")
    assert load_config(tmp_path).qa["evidence_min_relevance"] == 0.2
