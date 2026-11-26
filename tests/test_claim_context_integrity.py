import pytest

from researchwiki.models import Page, ParsedDocument, StructuredPaper
from researchwiki.qa.verification import statement_support
from researchwiki.verification.claims import verify_paper
from researchwiki.verification.revalidation import revalidation_report
from researchwiki.verification.text import quantities

SID = "f" * 64


def paper(statement, quote=None):
    return StructuredPaper(title="Evidence study", claims=[
        {"statement": statement, "claim_type": "finding", "evidence": {"quote": quote or statement}}
    ])


def document(*pages):
    return ParsedDocument("\n\n".join(pages), [Page(i, text) for i, text in enumerate(pages, 1)])


@pytest.mark.parametrize("raw,bad", [
    ("The model score is -\n1.0.", "The model score is 1.0."),
    ("Validation error is −2.7e-3.", "Validation error is 2.7e-3."),
    ("The concentration is 25 mM.", "The concentration is 25 mm."),
    ("The error is <5%.", "The error is 5%."),
    ("The gain is 5 percentage points.", "The gain is 5 percent."),
    ("The accuracy is 90 ± 2%.", "The accuracy is 90."),
    ("The score is 2–5.", "The score is 2."),
    ("We found no evidence that\n\nthe model reduces noise.", "the model reduces noise."),
    ("We found no evidence that the model reduces noise.", "the model reduces noise."),
    ("Only on clean data, the model reduces noise.", "the model reduces noise."),
    ("The model reduces noise if metadata is available.", "The model reduces noise"),
    ("Prior work reported that the model reduces noise.", "the model reduces noise."),
    ("据先前研究，该模型提高准确率。", "该模型提高准确率。"),
    ("The method is used for evaluation.", "The method is used for training."),
])
def test_only_context_complete_statement_can_be_published(raw, bad):
    src = document(raw)
    for proposed_quote in (raw, bad):
        claim, = verify_paper(paper(bad, proposed_quote), src, SID)["claims"]
        assert claim["verification"]["status"] != "supported", (raw, bad, proposed_quote)
    correct, = verify_paper(paper(raw.replace("-\n", "-"), raw), src, SID)["claims"]
    assert correct["verification"]["status"] == "supported", raw
    assert correct["verification"]["context_integrity"] == "complete"


def test_duplicate_quote_needs_parser_chunk_or_unchanged_human_anchor():
    text = "The model reduces noise."
    p, src = paper(text), document(text, text)
    p.claims[0]["evidence"].update(page=2, char_start=0)
    ambiguous, = verify_paper(p, src, SID)["claims"]
    assert ambiguous["verification"]["source_grounding"] == "ambiguous"
    assert ambiguous["verification"]["status"] == "pending_review"
    assert ambiguous["evidence"]["page_number"] is None
    p.claims[0]["extraction"] = {"chunk_id": "source-chunk"}
    p.extraction_meta["chunks"] = [{"chunk_id": "source-chunk", "segments": [
        {"page": 2, "char_start": 0, "char_end": len(text)}]}]
    chosen, = verify_paper(p, src, SID)["claims"]
    assert chosen["verification"]["status"] == "supported"
    assert chosen["evidence"]["page_number"] == 2
    old = verify_paper(paper(text), document(text), SID)
    old["claims"][0]["verification"].update(method="human_review", reviewer="editor")
    approved, = verify_paper(paper(text), src, SID, existing=old)["claims"]
    assert approved["verification"]["method"] == "human_review"
    assert approved["evidence"]["page_number"] == 1


def test_legacy_id_split_does_not_clone_manual_review():
    minus = "Model score is -\n1.0."
    plus = "Model score is 1.0."
    both = paper(minus)
    both.claims.append(paper(plus).claims[0])
    src = document(minus + "\n\n" + plus)
    old = verify_paper(both, src, SID)
    old["verifier_version"] = "source-claims-v2"
    negative, positive = old["claims"]
    legacy_id = positive["claim_id"]
    negative.update(claim_id=legacy_id)
    negative["verification"].update(method="human_review", status="contradicted", reviewer="editor")
    old.update(claims=[negative], audit=[{"claim_id": legacy_id, "reason": "reviewed minus case"}])
    new = verify_paper(both, src, SID, existing=old)
    a, b = new["claims"]
    assert a["previous_claim_id"] == legacy_id
    assert a["verification"]["method"] == "human_review"
    assert b["claim_id"] == legacy_id and b["verification"]["method"] == "deterministic_extractive"
    assert new["audit"] == old["audit"]
    diff = revalidation_report(old, new)
    assert set(diff["rows"][0]["new_ids"]) == {a["claim_id"], b["claim_id"]}
    assert verify_paper(both, src, SID, existing=new) == new


@pytest.mark.parametrize("bad,original", [
    ("The measured concentration is 25 mm.", "The measured concentration is 25 mM."),
    ("Test accuracy is 1%.", "Test accuracy is -\n1%."),
    ("Test accuracy is 1e-3%.", "Test accuracy is 1e-2%."),
    ("Test accuracy is 5%.", "Test accuracy is <5%."),
    ("Test accuracy improves by 5%.", "Test accuracy decreases by 5%."),
    ("Test accuracy improves by 5%.", "Test accuracy improves by 5 percentage points."),
])
def test_answer_has_same_sign_unit_bound_and_direction_checks(bad, original):
    assert statement_support(bad, [original])[0] in {"conflict", "insufficient"}
    assert statement_support(original, [original])[0] == "supported"


def test_numbers_preserve_scientific_notation_range_and_uncertainty():
    assert quantities("−1.0e−3") == quantities("-0.001")
    assert quantities("2–5") == quantities("2 to 5")
    assert quantities("2 ± 5%") != quantities("2 to 5%")
    assert quantities("<=5个百分点") == quantities("≤5 percentage points")


def test_full_stop_and_page_break_do_not_strip_explicit_conditions():
    incomplete = paper("The model reduces noise.")
    for doc in (document("The model reduces noise. This only holds when labels are clean."),
                document("Prior work reported the following.", "The model reduces noise."),
                document("We found no evidence that", "The model reduces noise.")):
        claim, = verify_paper(incomplete, doc, SID)["claims"]
        assert claim["verification"]["status"] == "pending_review"


def test_attested_physical_wraps_preserve_scientific_words_and_compounds():
    p = paper("The method uses contextual features.")
    doc = document("Contextual features appear here. The method uses contex-\ntual fea-\ntures.")
    good, = verify_paper(p, doc, SID)["claims"]
    assert good["verification"]["status"] == "supported"
    assert good["evidence"]["quote"] == "The method uses contex-\ntual fea-\ntures."
    p = paper("The model can resign contracts.")
    doc = document("We distinguish re-sign and resign. The model can re-\nsign contracts.")
    unresolved, = verify_paper(p, doc, SID)["claims"]
    assert unresolved["verification"]["quote_located"]
    assert unresolved["verification"]["status"] == "pending_review"


def test_answer_verification_checks_adjacent_sentences_in_each_source():
    answer = "The model reduces noise."
    assert statement_support(answer, ["We found no evidence that\n\n" + answer])[0] == "conflict"
    assert statement_support(answer, [answer + " This only holds under supervision."])[0] == "insufficient"
    assert statement_support(answer, ["Methods. " + answer])[0] == "supported"


def test_successive_supplements_keep_active_chunk_anchor_and_legacy_review(monkeypatch):
    from researchwiki.extraction import paper as extractor

    original = "The model uses held-out samples."
    replacement = "The model uses training samples."
    repeated = "The method improves sample selection."
    src = document(original + "\n\n" + repeated, replacement + "\n\n" + repeated)
    previous = StructuredPaper(title="A Paper on Sample Selection", methodology=original,
                               field_evidence=[{"field": "methodology", "quote": original}],
                               extraction_meta={"generation_revision": "g"})
    sid = SID
    baseline = verify_paper(previous, src, sid)
    prior = baseline["claims"][0]
    prior["verification"].update(status="contradicted", method="human_review")
    baseline["audit"].append({"claim_id": prior["claim_id"], "status": "contradicted"})

    cut = len(replacement) + 2
    chunk = {"chunk_id": "focus-A", "segments": [{"page": 2, "char_start": cut,
                                                    "char_end": cut + len(repeated)}]}
    added = {"claim_type": "method", "statement": repeated, "evidence": {"quote": repeated},
             "extraction": {"chunk_id": "focus-A"}}
    first = StructuredPaper(title=previous.title, methodology=replacement, claims=[added],
                            field_evidence=[{"field": "methodology", "quote": replacement}],
                            extraction_meta={"chunks": [chunk]})
    second = StructuredPaper(title=previous.title, topics=["Sampling"], extraction_meta={"chunks": []})
    patches = iter([first, second])
    monkeypatch.setattr(extractor, "_extract_chunks", lambda *_a, **_kw: next(patches))
    after = extractor.supplement_paper(src, previous, None, "method")
    first_bundle = verify_paper(after, src, sid, existing=baseline)
    final = extractor.supplement_paper(src, after, None, "overview")
    final_bundle = verify_paper(final, src, sid, existing=first_bundle)
    survivors = {r["statement"]:r for r in final_bundle["claims"]}
    assert survivors[original]["verification"]["method"] == "human_review"
    assert survivors[original]["verification"]["status"] == "contradicted"
    assert survivors[original]["evidence"]["quote"] == original
    assert survivors[repeated]["verification"]["status"] == "supported"
    assert survivors[repeated]["evidence"]["page_number"] == 2
    assert final_bundle["audit"] == baseline["audit"]
    assert final.extraction_meta["supplement_claim_chunks"] == [chunk]


def test_unchanged_legacy_statement_with_changed_binding_preserves_prior_and_records_conflict():
    from researchwiki.extraction.paper import _supplement_claims
    from researchwiki.models import EntityMention

    sentence = "The method uses held-out samples."
    old = StructuredPaper(title="An Evaluation Paper", methods=[EntityMention("Alpha", role=sentence)],
                          field_evidence=[{"field": "methods:Alpha", "quote": "Alpha uses held-out samples."}])
    new = StructuredPaper(title=old.title, methods=[EntityMention("Beta", role=sentence)],
                          field_evidence=[{"field": "methods:Beta", "quote": "Beta uses held-out samples."}])
    _, conflicts = _supplement_claims(old, new, StructuredPaper(title=old.title), "method")
    retained, = new.claims
    assert retained["entities"] == [{"type": "method", "name": "Alpha"}]
    assert retained["evidence"]["quote"] == "Alpha uses held-out samples."
    entry, = conflicts.values()
    assert entry["candidate"]["entities"] == [{"type": "method", "name": "Beta"}]
    assert entry["previous"]["quote"] != entry["candidate"]["quote"]

    # Old extraction caches stored arrays of quote candidates.
    old.claims = [{**retained, "evidence": [{"quote": "Alpha uses held-out samples."}]}]
    from copy import deepcopy
    current = deepcopy(old)
    update = StructuredPaper(title=old.title, claims=[{**retained, "subject": "Another Paper"}])
    _, conflicts = _supplement_claims(old, current, update, "method")
    entry, = conflicts.values()
    assert entry["previous"]["subject"] == old.title and entry["candidate"]["subject"] == "Another Paper"
