import json
from copy import deepcopy

from fastapi.testclient import TestClient

from researchwiki.models import ParsedDocument, Page, StructuredPaper
from researchwiki.verification.reading_details import review_batch
from researchwiki.verification.claims import factual_extraction_payload
from researchwiki.graph.roles import dataset_roles, _predicates
from researchwiki.wiki.entity_candidates import _candidate_item, definition_context


class Reviewer:
    enabled = True
    model = "local-test"
    provider = "stub"

    def __init__(self, responses=None):
        self.calls = []
        self.responses = responses
        self.last_response_meta = {}

    def structured(self, system, user, **kwargs):
        data = json.loads(user)
        self.calls.append(data)
        assert kwargs["json_max_retries"] == 0
        if self.responses is not None:
            return self.responses
        return {"reviews": [{"item": i, "refs": [i], "verdict": "supported"}
                            for i in range(1, len(data["items"]) + 1)],
                "equivalent_pairs": [[1, 2], [2, 3], [False, True], [1, 100]]}


def sample(count=3):
    quote = "The Alpha network preserves local structures."
    doc = ParsedDocument(quote, [Page(1, quote)], parser_id="p", parser_version="2")
    evidence = dict(status="quote_matched", page=1, char_start=0, char_end=len(quote), quote=quote,
                    parser_id="p", parser_version="2")
    rows = [dict(text="模型保持局部结构" + "。" * i, kind="method", entity="Alpha" if i != 2 else "Beta",
                 field="mechanism", evidence=dict(evidence)) for i in range(count)]
    return StructuredPaper("Network", source_hash="a"*64, knowledge_details=rows), doc


def test_localized_reviews_are_separate_and_bound_to_the_statement_and_span():
    paper, doc = sample()
    before = deepcopy(paper.to_dict())
    llm = Reviewer()
    result = review_batch(paper, doc, llm)
    assert result["counts"] == {"model_supported": 3}
    assert len(result["equivalent_pairs"]) == 1
    assert len(llm.calls) == 1
    assert review_batch(paper, doc, llm, result)["equivalent_pairs"] == result["equivalent_pairs"]
    assert len(llm.calls) == 1 and paper.to_dict() == before
    # A changed character or foreign parser cannot inherit a review.
    paper.knowledge_details[0]["text"] = "模型用来分类"
    paper.knowledge_details[1]["evidence"]["parser_version"] = "1"
    again = review_batch(paper, doc, llm, result, generate=False)
    assert again["counts"] == {"pending": 1, "model_supported": 1}
    assert again["invalid_anchors"] == 1 and not again["equivalent_pairs"]
    llm.model = "changed"
    assert review_batch(paper, doc, llm, result, generate=False)["remaining"] == 2


def test_invented_multiply_used_and_cross_assigned_references_do_not_approve():
    paper, doc = sample()
    bad = {"reviews": [{"item": True, "refs": [1], "verdict": "supported"},
                       {"item": 1, "refs": [1], "verdict": "supported"},
                       {"item": 1, "refs": [1], "verdict": "supported"},
                       {"item": 2, "refs": [1], "verdict": "supported"},
                       {"item": 3, "refs": [3], "verdict": "insufficient"}]}
    result = review_batch(paper, doc, Reviewer(bad))
    assert result["counts"] == {"pending": 2, "insufficient": 1}
    assert not result["equivalent_pairs"]


def test_rule_checks_and_batch_budget_survive_false_model_agreement():
    paper, doc = sample(11)
    paper.knowledge_details[-1]["text"] = "在 88% 的条件下保持结构。"
    llm = Reviewer()
    result = review_batch(paper, doc, llm)
    assert result["counts"] == {"rule_conflict": 1, "pending": 2, "model_supported": 8}
    final = review_batch(paper, doc, llm, result)
    assert len(llm.calls) == 2 and final["remaining"] == 0
    assert final["counts"]["rule_conflict"] == 1


def test_reading_projections_cannot_mutate_fact_fingerprint():
    paper, _ = sample()
    paper.extraction_meta["last_supplement"] = {"focus": "method"}
    initial = factual_extraction_payload(paper)
    paper.extraction_meta["chunk_entity_roles"] = [{"role":"test"}]
    paper.extraction_meta["last_supplement"]["chunk_entity_roles"] = []
    assert initial == factual_extraction_payload(paper)


def test_distinct_roles_from_same_original_remain_in_graph_and_confined_to_target():
    text = "We trained on AlphaSet. We tested on AlphaSet. Prior work validated on AlphaSet."
    assert dataset_roles(text, "AlphaSet") == {"TRAINED_ON", "TESTED_ON"}
    assert _predicates(text, [("d","dataset","AlphaSet")], None) == {
        (None, "d", "TRAINED_ON"), (None, "d", "TESTED_ON")}
    assert not dataset_roles(text, "OtherSet")


def test_source_scoped_acronyms_distinguish_local_senses():
    def entity(key, name, long):
        return {"canonical_id": key, "name": name, "type":"method", "sources":[key],
                "fingerprint": key, "aliases":[name], "definitions":[{"short":"ABC","long":long}]}
    left = entity("one", "Adaptive Block Classifier", "Adaptive Block Classifier")
    right = entity("two", "Another Binary Classifier", "Another Binary Classifier")
    assert definition_context(left, right) == "ambiguous"
    assert _candidate_item(left, right, {}) is None or _candidate_item(left, right, {})["warnings"]
    third = entity("three", "ABC", "Adaptive Block Classifier")
    singular = entity("four", "Graph Neural Network", "Graph Neural Network")
    plural = entity("five", "Graph Neural Networks", "Graph Neural Networks")
    assert definition_context(singular, plural) == "shared_definition"
    candidate = _candidate_item(left, third, {})
    assert any(row["code"] == "source_definition" for row in candidate["reasons"])


def test_reading_review_endpoints_without_a_document(tmp_path):
    from researchwiki.web import create_app
    with TestClient(create_app(tmp_path)) as client:
        url = "/api/documents/" + "d"*64 + "/reading-reviews"
        assert client.get(url).status_code == 404
        assert client.post(url, headers={"X-RW-Config-Action":"1"}).status_code == 404
    assert not (tmp_path/"data"/"reading_reviews").exists()


def test_web_review_roundtrip_preserves_original_claims_and_rechecks_live_source(tmp_path, monkeypatch):
    from researchwiki.app import ingest
    from researchwiki.config import load_config
    from researchwiki.web import create_app
    from researchwiki.web import reading_reviews

    quote = "The Alpha network preserves local structures."
    source = tmp_path / "paper.md"
    source.write_text("# Preserving local structure\n\n## Methods\n" + quote)

    class Extractor:
        enabled = True

        def structured(self, system, user):
            return {"title": "Preserving local structure", "methodology": quote, "methods": [{"name": "Alpha"}],
                    "knowledge_details": [{"kind": "method", "entity": "Alpha", "field": "mechanism",
                                           "text": "该网络保持局部结构。", "quote": quote}]}

    cfg = load_config(tmp_path)
    ingest(cfg, source, quality_mode="standard", llm_client=Extractor())
    extraction = next((tmp_path / "data/extractions").glob("*.json"))
    sid = extraction.stem
    claims = tmp_path / "data/claims" / (sid + ".json")
    original = (claims.read_bytes(), extraction.read_bytes())
    llm = Reviewer()
    monkeypatch.setattr(reading_reviews, "LLMClient", lambda config: llm)
    with TestClient(create_app(tmp_path)) as client:
        route = f"/api/documents/{sid}/reading-reviews"
        assert client.get(route).json()["remaining"] == 1
        assert client.post(route).status_code == 403
        response = client.post(route, headers={"X-RW-Config-Action": "1"})
        assert response.status_code == 200, response.text
        assert response.json()["counts"] == {"model_supported": 1}
        assert client.get(route).json()["counts"] == {"model_supported": 1}
        assert len(llm.calls) == 1 and original == (claims.read_bytes(), extraction.read_bytes())
        next((tmp_path / "raw/papers").glob("*")).write_text("changed original")
        assert client.get(route).status_code == 409


def test_typographic_matching_returns_only_current_chunk_unique_original():
    from researchwiki.extraction.evidence import locate_quote
    text = "The BRAT tool was conﬁgured for annotators. Opinions varied; other opin-\nions were accepted."
    doc = ParsedDocument(text, [Page(1, text)])
    for query, raw in [("tool was configured for annotators.", "tool was conﬁgured for annotators."),
                       ("other opinions were accepted.", "other opin-\nions were accepted.")]:
        span = locate_quote(doc, query)
        assert span["status"] == "quote_matched" and text[span["char_start"]:span["char_end"]] == raw
        assert locate_quote(doc, query, ranges={1: [(0, 10)]})["status"] == "unverified"
    dup = text + "\n" + text
    assert locate_quote(ParsedDocument(dup, [Page(1, dup)]), "tool was configured for annotators.")["status"] == "unverified"
    mixed = text + " The BRAT tool was configured for annotators."
    assert locate_quote(ParsedDocument(mixed, [Page(1, mixed)]), "tool was configured for annotators.")["status"] == "unverified"
    hard = "We re-sign the document. They also re-\nsign the document."
    assert locate_quote(ParsedDocument(hard, [Page(1, hard)]), "also resign the document.")["status"] == "unverified"
