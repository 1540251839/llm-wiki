import hashlib
from copy import deepcopy
from types import SimpleNamespace

import pytest

from researchwiki.config import Config, DEFAULT_CONFIG
from researchwiki.index.database import Database
from researchwiki.models import DocumentBlock, Page, ParsedDocument
from researchwiki.wiki.entity_identity_proof import IdentityProofIndex, might_define


def entity(name, *sources, kind="dataset"):
    return {"name": name, "type": kind, "sources": list(sources), "aliases": [name]}


def source(sid, text, *, blocks=(), aliases=()):
    doc = ParsedDocument(text, [Page(1, text)], list(blocks), parser_id="test", parser_version="1")
    return SimpleNamespace(source_id=sid, document=doc, paper=SimpleNamespace(title=sid), entity_aliases=aliases)


@pytest.mark.parametrize(("short", "title", "text", "quote"), [
    ("MHC", "MULTILINGUAL HATECHECK (MHC)",
     "We introduce Multilingual\nHateCheck (MHC), a suite of functional tests.",
     "Multilingual\nHateCheck (MHC)"),
    ("LoRA", "Low-Rank Adaptation", "We adopt LoRA（Low–Rank Adaptation）.", "LoRA（Low–Rank Adaptation）"),
    ("ner", "Named Entity Recognition", "We use named entity recognition (NER).", "named entity recognition (NER)"),
])
def test_verified_spans_cover_physical_page(short, title, text, quote):
    pair = [entity(short, "s"), entity(title, "s")]
    index = IdentityProofIndex.from_sources([source("s", text)], pair)
    result = index.compare(*pair)
    assert result["status"] == "verified" and result["unresolved_sources"] == []
    proof, = result["evidence"]
    assert proof["quote"] == text[proof["char_start"]:proof["char_end"]] == quote
    assert (proof["source_hash"], proof["page_number"], proof["parser_version"]) == ("s", 1, "1")


@pytest.mark.parametrize("text", [
    "We use ABC alongside Adaptive Benchmark Corpus.",
    "References\nAdaptive Benchmark Corpus (ABC).",
    "The multilingual Adaptive Benchmark Corpus (ABC) adds two languages.",
])
def test_title_similarity_and_unrelated_originals_cannot_confirm(text):
    pair = [entity("ABC", "s"), entity("Adaptive Benchmark Corpus (ABC)", "s")]
    index = IdentityProofIndex.from_sources([source("s", text)], pair)
    assert index.compare(*pair)["status"] == "none"


def test_table_and_disjoint_sources_do_not_confirm():
    text = "Adaptive Benchmark Corpus (ABC)"
    block = DocumentBlock("tab", 1, "Results", "table", text, char_end=len(text))
    a = entity("ABC", "s")
    b = entity("Adaptive Benchmark Corpus", "s")
    c = entity("Adaptive Benchmark Corpus", "t")
    index = IdentityProofIndex.from_sources([source("s", text, blocks=[block]), source("t", text)], [a, b, c])
    assert index.compare(a, b)["status"] == "none"
    assert index.compare(a, c)["status"] == "none"


def test_ambiguous_role_matches_only_the_attested_type_and_no_untyped_repeat():
    text = ("We present Adaptive Benchmark Corpus (ABC), a dataset from twelve labs. "
            "Adaptive Benchmark Corpus (ABC) performed well.")
    data = [entity(name, "s") for name in ("ABC", "Adaptive Benchmark Corpus (ABC)")]
    methods = [{**value, "type": "method"} for value in data]
    index = IdentityProofIndex.from_sources([source("s", text)], data + methods)
    assert index.compare(*data)["status"] == "verified"
    assert index.compare(*methods)["status"] == "none"
    assert IdentityProofIndex.from_sources([source("s", text)], methods).compare(*methods)["status"] == "none"


def test_same_abbreviation_across_sources_keeps_both_grounded_senses():
    a, b = entity("ANC", "1", "2"), entity("Annotated News Corpus", "1")
    docs = [source("1", "Annotated News Corpus (ANC) is a dataset."),
            source("2", "Aerial Navigation Corpus (ANC) is a dataset.")]
    result = IdentityProofIndex.from_sources(docs, [a, b]).compare(a, b)
    assert result["status"] == "ambiguous"
    assert {e["source_id"] for e in result["evidence"]} == {"1", "2"}


def test_a_locally_folded_competing_sense_outside_the_short_page_blocks_global_identity():
    a, b = entity("ANC", "1"), entity("Annotated News Corpus", "1")
    other = entity("Aerial Navigation Corpus", "2")
    cached = [{"kind": "dataset", "short": "ANC", "long": "Aerial Navigation Corpus"}]
    docs = [source("1", "Annotated News Corpus (ANC) is a dataset."),
            source("2", "Aerial Navigation Corpus (ANC) is a dataset.", aliases=cached)]
    index = IdentityProofIndex.from_sources(docs, [a, b, other])
    assert index.compare(a, b)["status"] == "ambiguous"
    # An ungrounded cached alternative cannot veto the verified proof.
    docs[1] = source("2", "The aerial corpus only.", aliases=cached)
    result = IdentityProofIndex.from_sources(docs, [a, b, other]).compare(a, b)
    assert result["status"] == "verified" and result["unresolved_sources"] == []


def test_verified_short_name_requires_all_bare_name_sources_for_global_coverage():
    a, b = entity("ANC", "1", "2", "3"), entity("Annotated News Corpus", "1")
    docs = [source("1", "Annotated News Corpus (ANC) is a dataset."),
            source("2", "We use ANC (Annotated News Corpus)."),
            source("3", "We tested ANC.")]
    result = IdentityProofIndex.from_sources(docs, [a, b]).compare(a, b)
    assert result["status"] == "verified"
    assert result["covered_sources"] == ["1", "2"] and result["unresolved_sources"] == ["3"]


def test_substring_letters_and_competing_names_are_not_heuristic_expansions():
    assert not might_define(entity("BERT"), entity("Bilateral Multimodal Fusion"))
    assert not might_define(entity("HateCheck"), entity("MULTILINGUAL HATECHECK (MHC)"))
    assert not might_define(entity("ALFUS-CA"), entity("ALFUS-SA"))
    assert not might_define(entity("SA"), entity("Sentiment Analysis", kind="topic"))


def test_replaced_or_tampered_original_cannot_supply_a_definition(tmp_path):
    cfg = Config(root=tmp_path, **deepcopy(DEFAULT_CONFIG))
    text = "We present Adaptive Benchmark Corpus (ABC)."
    raw = tmp_path / "source.txt"
    raw.write_text(text)
    sid = hashlib.sha256(raw.read_bytes()).hexdigest()
    db = Database(cfg.db_path)
    try:
        db.register_source(sid, str(raw), str(raw), "text/plain", raw.stat().st_size)
    finally:
        db.close()
    pair = [entity("ABC", sid), entity("Adaptive Benchmark Corpus", sid)]
    assert IdentityProofIndex(cfg, pair).compare(*pair)["status"] == "verified"
    raw.write_text(text + " modified")
    assert IdentityProofIndex(cfg, pair).compare(*pair)["status"] == "none"


def test_two_fully_named_records_share_letters_but_define_different_senses():
    pair = [entity("Annotated News Corpus (ANC)", "1"), entity("Aerial Navigation Corpus (ANC)", "2")]
    docs = [source("1", "The Annotated News Corpus (ANC) is a dataset."),
            source("2", "We release an Aerial Navigation Corpus (ANC).")]
    assert might_define(*pair)
    assert IdentityProofIndex.from_sources(docs, pair).compare(*pair)["status"] == "ambiguous"
    docs[1] = source("2", "We also mention ANC.")
    assert IdentityProofIndex.from_sources(docs, pair).compare(*pair)["status"] == "none"


@pytest.mark.parametrize("text", [
    "We use the small Adaptive Benchmark Corpus (ABC).",
    "We evaluate version 2 Adaptive Benchmark Corpus (ABC).",
    "We test the Adaptive Benchmark Corpus (ABC) version 2.",
    "ABC does not stand for Adaptive Benchmark Corpus (ABC).",
])
def test_scope_or_explicit_denial_cannot_be_trimmed_away_to_prove_base_identity(text):
    pair = [entity("ABC", "s"), entity("Adaptive Benchmark Corpus", "s")]
    assert IdentityProofIndex.from_sources([source("s", text)], pair).compare(*pair)["status"] == "none"
