"""Original-text retrieval stays intact; the Wiki may only propose further original passages."""
import hashlib
import json
from contextlib import closing

import pytest

from researchwiki.app import ingest
from researchwiki.config import load_config
from researchwiki.index.database import Database
from researchwiki.qa.concise import locate_quote, try_concise, verify_concise
from researchwiki.qa.engine import answer_with_metadata
from researchwiki.qa.evidence_strategy import preserve_original_evidence
from researchwiki.qa.query import knowledge_route, plan_question
from researchwiki.qa.retrieval import retrieve_plan
from researchwiki.retrieval.ranking import ChatRerankClient, rank_evidence


TITLE = "Reliable Training for Annotations"
FACT = "We use downweighting for mislabeled examples in every training batch."
GUIDE = "We use GateNet for learning a threshold over annotator agreement."
FILLER = " ".join("Section %d discusses corpus statistics and annotation logistics in general terms." % n for n in range(1, 11))
# Padding that shares no word with the questions, so the key sentences sit in chunks of their own.
NEUTRAL = " ".join(["Quartz zebra umbrella violin meadow lantern harbor."] * 6)


def _item(key, score=None, start=0):
    row = {"retrieval_key": key, "evidence_type": "raw_excerpt",
           "sources": [{"source_id": "s", "page_number": 1, "char_start": start, "char_end": start + 20}]}
    if score is not None:
        row["a6_score"] = score
    return row


def _keys(rows):
    return [row["retrieval_key"] for row in rows]


def test_protect_top3_keeps_raw_retrievals_first_three():
    base = [_item("a", 0.1), _item("b", 0.1), _item("c", 0.1), _item("d", 0.2), _item("e", 0.9)]
    wiki = [_item("w1", 1.0), _item("w2", 0.5), _item("w3", 0.0)]
    assert _keys(preserve_original_evidence(base, wiki, 5, "protect_top3")) == ["a", "b", "c", "w1", "e"]


def test_fuse_orders_every_seat_by_score_and_ties_keep_the_raw_passage():
    base = [_item("a", 0.3), _item("b", 0.9)]
    wiki = [_item("w", 0.9), _item("zero", 0.0)]
    assert _keys(preserve_original_evidence(base, wiki, 2, "fuse")) == ["b", "w"]
    assert _keys(preserve_original_evidence([_item("a", 0.9), _item("b", 0.9)], wiki, 2, "fuse")) == ["a", "b"]


def test_extend_appends_and_never_replaces():
    base = [_item("a", 0.1), _item("b", 0.1)]
    wiki = [_item("w1", 0.4), _item("w2", 0.9), _item("zero", 0.0)]
    assert _keys(preserve_original_evidence(base, wiki, 2, "extend", 3)) == ["a", "b", "w2", "w1"]
    assert _keys(preserve_original_evidence(base, wiki, 2, "extend", 1)) == ["a", "b", "w2"]


def test_without_wiki_candidates_every_mode_returns_raw_retrievals_own_order():
    base = [_item("a"), _item("b"), _item("c"), _item("d")]
    for mode in ("extend", "protect_top3", "fuse"):
        assert _keys(preserve_original_evidence(base, [], 3, mode, 3)) == ["a", "b", "c"]
    with pytest.raises(ValueError):
        preserve_original_evidence(base, [], 3, "other")


class Grader:
    """A chat model that grades by a keyword, and records what it was asked."""
    enabled = True

    def __init__(self, keyword="", reply=None):
        self.keyword, self.reply, self.prompts = keyword, reply, []
        self.last_response_meta = {"usage": {"prompt_tokens": 11, "total_tokens": 12}}

    def generate(self, system, user, temperature=0, json_mode=False, max_output_tokens=None):
        self.prompts.append(user)
        if self.reply is not None:
            return self.reply
        passages = user.split("Passages:\n", 1)[1].split("\n")
        return json.dumps({"grades": {str(n): 3 if self.keyword in text else 0 for n, text in enumerate(passages, 1)}})


def _candidate(key, text, retrieval, kind="raw_excerpt"):
    return {"retrieval_key": key, "content": text, "evidence_type": kind, "normalized_retrieval_score": retrieval,
            "sources": [{"source_id": "s", "page_number": 1, "char_start": 0, "char_end": 9, "source_hash_verified": True}]}


def test_chat_grader_reorders_candidates_and_reads_the_matched_passage():
    grader = Grader("threshold")
    settings = {"rerank": {"enabled": True, "provider": "llm", "_client": grader},
                "ranking": {"mmr_lambda": 1}}
    first = _candidate("first", "Corpus statistics.", 1.0)
    parent = {**_candidate("second", "A long parent window.", 0.5), "matched_child": {"content": "A threshold is learned."}}
    ranked, stats = rank_evidence("How is the threshold learned?", [first, parent], 2, settings)
    assert stats["rerank_status"] == "applied" and _keys(ranked) == ["second", "first"]
    assert "A threshold is learned." in grader.prompts[0] and "A long parent window." not in grader.prompts[0]
    assert ranked[0]["ranking_details"]["rerank"] == 1.0


@pytest.mark.parametrize("reply", ['{"grades": {"1": 3}}', '{"grades": {"1": 3, "2": 9}}', "not json",
                                   '{"grades": {"1": 3, "2": 1.5}}'])
def test_an_incomplete_or_invalid_grading_falls_back_to_the_ungraded_order(reply):
    settings = {"rerank": {"enabled": True, "provider": "llm", "_client": Grader(reply=reply)}, "ranking": {"mmr_lambda": 1}}
    ranked, stats = rank_evidence("q", [_candidate("first", "one", 1.0), _candidate("second", "two", 0.5)], 2, settings)
    assert stats["rerank_status"] == "unavailable_fallback" and _keys(ranked) == ["first", "second"]
    assert ranked[0]["ranking_details"]["rerank"] is None


def test_chat_grader_accepts_list_replies_and_reports_usage_to_a_run_budget():
    class Meter:
        def __init__(self):
            self.calls = []

        def reserve_external(self, kind, size):
            self.calls.append(("reserve", kind, size > 0))
            return 7

        def record_external_usage(self, kind, usage, hold):
            self.calls.append(("record", kind, usage, hold))

    meter = Meter()
    client = ChatRerankClient({"enabled": True, "_client": Grader(reply='{"grades": [0, 3]}'), "_request_meter": meter})
    assert client.rerank("q", [_candidate("a", "one", 1.0), _candidate("b", "two", 1.0)]) == [0.0, 1.0]
    assert meter.calls == [("reserve", "rerank", True), ("record", "rerank", {"prompt_tokens": 11, "total_tokens": 12}, 7)]
    assert not ChatRerankClient({"enabled": False, "_client": Grader()}).available
    assert not ChatRerankClient({"enabled": True}).available


def test_ranking_ablations_are_settings_and_defaults_keep_the_old_behaviour():
    raw = [_candidate("raw%d" % n, "raw text %d" % n, 1.0 - n / 100) for n in range(3)]
    claim = _candidate("wiki:claim", "a claim", 0.2, "supported_claim")
    default, _ = rank_evidence("q", [*raw, claim], 2, {"ranking": {"mmr_lambda": 1}})
    assert default[-1]["retrieval_key"] == "wiki:claim" and default[-1]["ranking_details"]["wiki_boost"] == 0.05
    free, _ = rank_evidence("q", [*raw, claim], 2, {"ranking": {"mmr_lambda": 1, "type_quota": False, "wiki_boost": 0}})
    assert _keys(free) == ["raw0", "raw1"]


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
    body = "\n\n".join([FILLER, NEUTRAL, FACT, NEUTRAL, GUIDE, NEUTRAL])
    primary = _import(config, TITLE, body, Extraction())
    other = _import(config, "Operating Points under Drift", "\n\n".join([FILLER, NEUTRAL, FACT, NEUTRAL]))
    with closing(Database(config.db_path)) as db:
        yield config, db, primary, other


def _run(config, db, question, strategy, ids, scope="hybrid", k=3, **settings):
    config.retrieval.update(settings)
    trace = []
    rows = retrieve_plan(config, db, plan_question(question), k, scope, ids, trace.append, strategy=strategy)
    return rows, trace


def _texts(rows):
    return " ".join(row["content"] for row in rows)


def test_a_claim_location_reaches_a_passage_that_the_question_wording_cannot(library):
    config, db, primary, _ = library
    question = "如何对错标样本降权？"
    raw, _ = _run(config, db, question, "A2", [primary], scope="raw")
    assert FACT not in _texts(raw)
    found, trace = _run(config, db, question, "A6", [primary], a6_preservation="fuse")
    assert FACT in _texts(found)
    assert {row["evidence_type"] for row in found} == {"raw_excerpt"}
    assert all(span["source_hash_verified"] for row in found for span in row["sources"])
    hit = next(row for row in found if FACT in row["content"])
    assert "wiki_guided_original" in hit["retrieval_signals"]
    stage = next(event for event in trace if event["stage"] == "a6_preservation")
    assert stage["judge"] == "lexical" and stage["wiki_selected"] >= 1
    assert [event["strategy"] for event in trace if event["stage"] == "retrieval_strategy"] == ["A6"]
    assert not _run(config, db, question, "A6", [primary], a6_claim_anchors="off", a6_preservation="fuse")[1][-2]["wiki_selected"]


def test_wiki_found_passages_never_leave_the_selected_papers(library):
    config, db, primary, other = library
    question = "如何对错标样本降权？"
    rows, _ = _run(config, db, question, "A6", [other], a6_preservation="fuse")
    assert {span["source_id"] for row in rows for span in row["sources"]} <= {other}
    assert not _run(config, db, question, "A6", [])[0]
    both, _ = _run(config, db, question, "A6", [primary, other], a6_preservation="fuse", k=4)
    assert {span["source_id"] for row in both for span in row["sources"]} <= {primary, other}


def test_raw_retrievals_first_three_survive_and_extend_adds_seats(library):
    config, db, primary, _ = library
    question = "logistics 错标样本降权"
    raw, _ = _run(config, db, question, "A2", [primary], scope="raw", k=3)
    assert len(raw) == 3 and FACT not in _texts(raw)
    kept, _ = _run(config, db, question, "A6", [primary], a6_preservation="protect_top3", k=3)
    assert _keys(kept) == _keys(raw)
    extended, _ = _run(config, db, question, "A6", [primary], a6_preservation="extend", a6_extra=2, k=3)
    assert _keys(extended)[:3] == _keys(raw) and 3 < len(extended) <= 5 and FACT in extended[3]["content"]


def test_a_grader_decides_between_raw_and_wiki_found_passages(library):
    config, db, primary, _ = library
    question = "logistics 错标样本降权"
    grader = Grader("downweighting")
    rows, trace = _run(config, db, question, "A6", [primary], a6_preservation="fuse", k=3,
                       rerank={"enabled": True, "provider": "llm", "_client": grader})
    assert FACT in rows[0]["content"]
    assert next(event for event in trace if event["stage"] == "a6_preservation")["judge"] == "rerank"
    assert all("_client" not in json.dumps(event, default=str) for event in trace)


def test_without_a_wiki_or_with_an_explicit_scope_a6_is_plain_retrieval(tmp_path, library):
    (tmp_path / "plain").mkdir()
    plain = load_config(tmp_path / "plain")
    sid = _import(plain, "Basic Only", FACT + "\n\n" + FILLER)
    with closing(Database(plain.db_path)) as db:
        raw, _ = _run(plain, db, "downweighting mislabeled", "A2", [sid], scope="raw")
        assert _keys(_run(plain, db, "downweighting mislabeled", "A6", [sid])[0]) == _keys(raw)
    config, db, primary, _ = library
    assert _keys(_run(config, db, "GateNet", "A6", [primary], scope="raw")[0]) == _keys(_run(config, db, "GateNet", "A2", [primary], scope="raw")[0])
    wiki_only, _ = _run(config, db, "GateNet threshold", "A6", [primary], scope="wiki")
    assert wiki_only and {row["evidence_type"] for row in wiki_only} == {"supported_claim"}


def test_a_located_span_maps_to_its_indexed_chunk(library):
    config, db, primary, _ = library
    bundle = json.loads((config.root / "data" / "claims" / (primary + ".json")).read_text())
    evidence = next(c for c in bundle["claims"] if c["statement"] == FACT)["evidence"]
    rows = db.source_chunks_covering(primary, [(evidence["page_number"], evidence["char_start"], evidence["char_end"]),
                                               (evidence["page_number"], 10**7, 10**7 + 5)])
    assert len(rows) == 1 and FACT[:40] in rows[0]["content"] and rows[0]["source_hash_verified"]


def test_only_recognised_precise_questions_get_the_short_answer_style():
    def use(question, **options):
        return knowledge_route(question, **options)["knowledge_use"]

    # Several papers do not make a question a synthesis: each paper's own number is still a fact.
    assert use("比较这几篇论文各自的样本量") == "precise_fact"
    assert use("What baseline model is used?") == "precise_fact"
    assert use("What is the size of the parallel corpus used to train the model constraints?") == "precise_fact"
    assert use("what debates dataset was used?") == "precise_fact"
    assert use("How does enforcing agreement between parse trees work across different languages?") == "knowledge_explanation"
    assert use("Compare the methods and their limitations") == "research_synthesis"
    assert use("请介绍一下") == "unclassified"


def test_an_explicit_scope_or_strategy_is_never_replaced():
    assert knowledge_route("What baseline model is used?")["path"] == "original_plus_wiki"
    assert knowledge_route("请介绍一下") == {"knowledge_use": "unclassified", "path": "original_plus_wiki",
                                           "reason": "uncertain", "locked": False}
    for scope in ("wiki", "raw"):
        explicit = knowledge_route("What is a method?", evidence_scope=scope)
        assert explicit["locked"] is True and explicit["path"] == scope
    historical = knowledge_route("compare the methods", explicit_strategy="A4")
    assert historical["locked"] is True and historical["strategy"] == "A4"


def test_routing_switches_retrieval_only_when_nothing_was_chosen(library):
    from researchwiki.qa.acquisition import acquire_evidence
    config, db, primary, _ = library
    config.qa.update(knowledge_route=True, paper_reading="off")

    def stages(scope="hybrid", evidence_strategy="A2"):
        config.retrieval["evidence_strategy"] = evidence_strategy
        trace = []
        rows = acquire_evidence(config, db, "如何对错标样本降权？", 3, scope, trace.append, source_ids=[primary])
        route = next(event for event in trace if event["stage"] == "knowledge_route")
        strategy = next(event["strategy"] for event in trace if event["stage"] == "retrieval_strategy")
        return rows, route, strategy

    rows, route, strategy = stages()
    assert (route["locked"], strategy) == (False, "A6") and {row["evidence_type"] for row in rows} == {"raw_excerpt"}
    assert stages("raw")[1:] == ({"stage": "knowledge_route", "status": "completed", "knowledge_use": "knowledge_explanation",
                                  "path": "raw", "reason": "explicit_raw", "locked": True}, "A2")
    wiki_rows, wiki_route, _ = stages("wiki")
    assert wiki_route["locked"] and all(row["evidence_type"] == "supported_claim" for row in wiki_rows)
    assert stages(evidence_strategy="A4")[2] == "A4"
    config.qa["knowledge_route"] = False
    config.retrieval["evidence_strategy"] = "A2"
    trace = []
    acquire_evidence(config, db, "如何对错标样本降权？", 3, "hybrid", trace.append, source_ids=[primary])
    assert not [event for event in trace if event["stage"] == "knowledge_route"]
    assert next(event["strategy"] for event in trace if event["stage"] == "retrieval_strategy") == "A2"


SOURCES = [{"citation_index": 1, "wiki_excerpt": "We use the same baseline as used by lang2011unsupervised. "
            "The corpus has 1500 sentences. The debates come from “Intelligence Squared Debates” (IQ2 for short). "
            "All experiments use English reviews.",
            "provenance": [{"quote": "The corpus has 1500 sentences."}]}]


def _check(question="", **payload):
    return verify_concise({"status": "answered", "evidence_ids": [1], **payload}, SOURCES, question)


def test_a_supported_core_survives_an_unsupported_explanation():
    checked = _check(answer="1500 sentences.", evidence_quote="The corpus has 1500 sentences.",
                     explanation="It was collected in 2019 from news sites.")
    assert checked["answer"] == "1500 sentences" and checked["status"] == "answered"
    assert checked["explanation"] == "" and checked["removed_explanation"].startswith("It was collected")
    assert checked["concise_status"] == "explanation_removed" and checked["core_check"] == "answer_words_in_evidence"
    kept = _check(answer="1500 sentences", explanation="The corpus has 1500 sentences.")
    assert kept["explanation"] and kept["concise_status"] == "answered"


def test_wording_from_the_paper_is_accepted_without_a_verbatim_match():
    checked = _check(answer="Intelligence Squared Debates (IQ2)", evidence_quote="x")
    assert checked["status"] == "answered" and checked["answer_coverage"] == 1.0
    assert _check(answer="the same baseline as lang2011unsupervised")["status"] == "answered"
    assert _check(answer="1500 个句子")["status"] == "answered"


def test_words_or_numbers_absent_from_the_cited_text_reject_the_core():
    wrong = _check(answer="9000 sentences")
    assert (wrong["answer"], wrong["reason"], wrong["unverified_answer"]) == ("Unanswerable", "number_not_in_evidence", "9000 sentences")
    assert _check(answer="the Penn Treebank parser")["reason"] == "answer_words_not_in_evidence"
    assert verify_concise({"answer": "1500 sentences", "evidence_ids": [4], "status": "answered"}, SOURCES)["reason"] == "missing_evidence"
    assert verify_concise({"answer": "1500 sentences", "evidence_ids": [], "status": "answered"}, SOURCES)["reason"] == "missing_evidence"


def test_yes_or_no_needs_a_real_sentence_about_the_question():
    question = "Do they report results only on English data?"
    good = _check(question, answer="yes", evidence_quote="All experiments use English reviews.")
    assert (good["answer"], good["core_check"], good["quote_located"]) == ("Yes", "quote_located", "exact")
    assert good["supporting_sentence"] == "All experiments use English reviews."
    assert _check(question, answer="Yes", evidence_quote="")["reason"] == "no_supporting_sentence"
    assert _check(question, answer="No", evidence_quote="The authors evaluate on German data as well.")["reason"] == "no_supporting_sentence"
    assert _check(question, answer="Yes", evidence_quote="The corpus has 1500 sentences.")["reason"] == "sentence_unrelated_to_question"
    assert verify_concise({"answer": "Unanswerable", "status": "unanswerable"}, SOURCES)["concise_status"] == "unanswerable"


def test_quote_location_tolerates_quote_marks_and_spacing():
    evidence = SOURCES[0]["wiki_excerpt"]
    assert locate_quote('The debates come  from "Intelligence Squared Debates" (IQ2 for short).', evidence)["match"] == "exact"
    near = locate_quote("The debates come from the Intelligence Squared Debates, IQ2 for short", evidence)
    # A near match reports the paper's sentence, not the model's wording of it.
    assert near["match"] == "near" and near["sentence"].startswith('The debates come from "Intelligence Squared Debates"')
    assert locate_quote("An unrelated sentence about parsing accuracy on newswire.", evidence) is None


def test_a_list_answer_reads_as_text_and_each_item_must_be_in_the_paper():
    checked = _check(answer=["1500 sentences", "English reviews"])
    assert checked["answer"] == "1500 sentences; English reviews" and checked["status"] == "answered"
    assert _check(answer=["1500 sentences", "German tweets"])["reason"] == "answer_words_not_in_evidence"


class Answerer:
    enabled = True
    provider = model = "stub"

    def __init__(self, reply):
        self.reply, self.user = reply, ""

    def generate(self, system, user, temperature=0, json_mode=False, max_output_tokens=None):
        self.user = user
        return self.reply


def _evidence(text):
    return [{"retrieval_key": "raw:s:1:0:%d" % len(text), "evidence_type": "raw_excerpt", "verification_status": "raw_excerpt",
             "title": "Paper", "content": text, "retrieval_signals": ["original_text"],
             "sources": [{"source_id": "s" * 64, "page_number": 1, "char_start": 0, "char_end": len(text),
                          "evidence_text": text, "quote": text, "source_hash_verified": True, "locator": "page:1#chars=0-%d" % len(text)}]}]


def test_the_answerer_sees_whole_passages_and_the_result_keeps_the_unverified_answer():
    text = ("Background. " * 160) + "The corpus has 1500 sentences."
    model = Answerer(json.dumps({"answer": "1500 sentences", "evidence_quote": "The corpus has 1500 sentences.",
                                 "evidence_ids": [1], "explanation": "", "status": "answered"}))
    result = answer_with_metadata("What is the size of the corpus?", _evidence(text), model,
                                  {"concise_facts": True, "wiki_language": "en", "top_k": 5})
    assert len(text) > 1500 and "The corpus has 1500 sentences." in model.user
    assert result["mode"] == "concise_answer" and result["answer"] == "1500 sentences [1]"
    assert result["concise"]["unverified_answer"] == "1500 sentences" and result["sources"][0]["citation_index"] == 1
    rejected = answer_with_metadata("What is the size of the corpus?", _evidence(text),
                                    Answerer(json.dumps({"answer": "9000 sentences", "evidence_ids": [1], "status": "answered"})),
                                    {"concise_facts": True, "wiki_language": "en", "top_k": 5})
    assert rejected["mode"] == "no_evidence" and rejected["answer"] == "Unanswerable"
    assert rejected["concise"]["unverified_answer"] == "9000 sentences"
    assert try_concise("q", "context", [], Answerer("no object here"), {}, {}) is None


def test_a_yes_or_no_answer_shows_the_sentence_it_rests_on_and_says_it_was_not_checked():
    text = "All experiments use English reviews. " + "Background. " * 20
    reply = json.dumps({"answer": "Yes", "evidence_quote": "All experiments use English reviews.",
                        "evidence_ids": [1], "explanation": "", "status": "answered"})
    question = "Do they report results only on English data?"
    english = answer_with_metadata(question, _evidence(text), Answerer(reply), {"concise_facts": True, "wiki_language": "en"})
    assert english["answer"].startswith("Yes [1]") and "All experiments use English reviews." in english["answer"]
    assert "not independently checked" in english["answer"] and english["concise"]["core_check"] == "quote_located"
    chinese = answer_with_metadata(question, _evidence(text), Answerer(reply), {"concise_facts": True, "wiki_language": "zh-CN"})
    assert "未经独立核验" in chinese["answer"]


class ServerModel:
    """Stands in for the provider on the server: grades passages, then gives a short answer."""
    enabled = True
    provider = model = "stub"
    base_url, timeout_seconds = "", 1
    api_key = "sk-never-shown-000000"
    prompts = []

    def __init__(self, *_args, **_kwargs):
        self.last_response_meta = {"usage": {}}

    def generate(self, system, user, temperature=0, json_mode=False, max_output_tokens=None):
        ServerModel.prompts.append(system[:20])
        if "Passages:\n" in user:
            passages = user.split("Passages:\n", 1)[1].split("\n")
            return json.dumps({"grades": {str(n): 3 if "downweighting" in text else 1 for n, text in enumerate(passages, 1)}})
        return json.dumps({"answer": "downweighting", "evidence_ids": [1], "explanation": "", "status": "answered",
                           "evidence_quote": FACT})


def test_the_experimental_path_runs_through_the_api_and_the_stream(library, monkeypatch):
    from fastapi.testclient import TestClient
    import researchwiki.app as application
    import researchwiki.llm.client as provider
    from researchwiki.web.app import create_app
    config, db, primary, _ = library
    (config.root / "config.yaml").write_text(
        "wiki:\n  language: en\nqa:\n  knowledge_route: true\n  paper_reading: 'off'\n"
        "retrieval:\n  evidence_strategy: A2\n  query_rewrite: false\n  a6_preservation: fuse\n  expansion:\n    parent: false\n    neighbors: 0\n"
        "  rerank:\n    enabled: true\n    provider: llm\n",
        encoding="utf-8")
    import researchwiki.web.app as web
    for module in (application, provider, web):
        monkeypatch.setattr(module, "LLMClient", ServerModel)
    ServerModel.prompts = []
    payload = {"question": "What baseline for logistics 错标样本降权 is used?", "source_ids": [primary], "top_k": 3}
    with TestClient(create_app(config.root)) as client:
        answer = client.post("/api/ask", json=payload).json()
        stages = {event["stage"]: event for event in answer["retrieval_trace"]}
        assert stages["knowledge_route"]["knowledge_use"] == "precise_fact" and not stages["knowledge_route"]["locked"]
        assert stages["a6_preservation"]["judge"] == "rerank" and stages["retrieval_strategy"]["strategy"] == "A6"
        assert answer["mode"] == "concise_answer" and answer["answer"].startswith("downweighting [1]")
        assert answer["concise"]["core_check"] == "answer_words_in_evidence"
        assert all(source["type"] == "source" for source in answer["sources"])
        stream = client.post("/api/ask/stream", json=payload).text
        assert "concise_verification" in stream and "downweighting" in stream
        assert "sk-never-shown" not in json.dumps(answer) + stream
        # A chosen scope or strategy is kept; the default request above was the only one rerouted.
        chosen = client.post("/api/ask", json={**payload, "evidence_strategy": "A4"}).json()
        assert next(e for e in chosen["retrieval_trace"] if e["stage"] == "retrieval_strategy")["strategy"] == "A4"
        assert client.post("/api/ask", json={**payload, "evidence_strategy": "A6"}).status_code == 200
        assert client.post("/api/ask", json={**payload, "evidence_strategy": "A7"}).status_code == 422
        settings = client.get("/api/settings").json()["retrieval"]
        assert settings["rerank_enabled"] is True and settings["rerank_configured"] is True
    assert any(prompt.startswith("You grade") for prompt in ServerModel.prompts)


def test_deep_analysis_tools_keep_their_pinned_retrieval(library, monkeypatch):
    import researchwiki.research.tools as tools
    config, db, primary, _ = library
    config.qa["knowledge_route"] = True
    config.retrieval["evidence_strategy"] = "A6"
    config.retrieval["rerank"] = {"enabled": True, "provider": "llm", "_client": Grader("downweighting")}
    seen = {}

    def capture(cfg, *_args, **_kwargs):
        seen.update(strategy=cfg.retrieval["evidence_strategy"], route=cfg.qa["knowledge_route"], rerank=cfg.retrieval["rerank"])
        return []

    class Run:
        lock, queries = None, 0

        def read_slot(self, _count):
            pass

        def tool_slot(self):
            return self

        def check(self):
            pass

    monkeypatch.setattr(tools, "acquire_evidence", capture)
    tools.ResearchTools(config, db, Run(), {}, "hybrid").acquire("GateNet", "hybrid", [primary], 3)
    assert seen == {"strategy": "A2", "route": False, "rerank": {"enabled": False}}


def test_new_settings_are_validated(tmp_path):
    (tmp_path / "config.yaml").write_text("retrieval:\n  rerank:\n    enabled: true\n    provider: magic\n", encoding="utf-8")
    with pytest.raises(ValueError, match="provider"):
        load_config(tmp_path)
    (tmp_path / "config.yaml").write_text("retrieval:\n  a6_claim_anchors: everything\n", encoding="utf-8")
    with pytest.raises(ValueError, match="a6_claim_anchors"):
        load_config(tmp_path)
    (tmp_path / "config.yaml").write_text("retrieval:\n  rerank:\n    enabled: true\n    provider: llm\n", encoding="utf-8")
    config = load_config(tmp_path)
    assert config.retrieval["evidence_strategy"] == "A0" and config.qa["knowledge_route"] is False
    assert config.qa["concise_facts"] is False and config.retrieval["a6_claim_anchors"] == "located"
