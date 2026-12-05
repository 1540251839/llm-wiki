"""Read-only replay of source-anchored extraction labels and partial gold."""
import hashlib
import json

import pytest

from benchmarks.knowledge_extraction import evaluate, metric, reference_anchors, template
from researchwiki.extraction.document_knowledge import record_document_aliases
from researchwiki.models import EntityMention, StructuredPaper
from researchwiki.parsing.registry import document_parser_identity, parse_document


def make_snapshot(root, *, with_alias):
    text = ("A Graph Encoding Study\n\n"
            "We introduce Graph Neural Network (GNN).\n\n"
            "We use GNN to encode the graph.")
    statement = "We use GNN to encode the graph."
    sid = hashlib.sha256(text.encode()).hexdigest()
    raw = root / "raw" / "papers" / (sid + ".txt")
    raw.parent.mkdir(parents=True)
    raw.write_text(text, encoding="utf-8")
    document = parse_document(raw)
    page = document.pages[0].text
    start = page.index(statement)
    anchor = {"source_id": sid, "page": 1, "start": start, "end": start + len(statement),
              "text_sha256": hashlib.sha256(statement.encode()).hexdigest()}
    paper = StructuredPaper(title="A Graph Encoding Study", source_hash=sid,
        methods=[EntityMention("Graph Neural Network"), EntityMention("GNN")],
        extraction_meta=document_parser_identity(document),
        claims=[{"statement": statement, "claim_type": "method",
                 "entities": [{"type": "method", "name": "GNN"}], "evidence": {"quote": statement}}])
    if with_alias:
        assert record_document_aliases(paper, document)
    cache = root / "data" / "extractions" / (sid + ".json")
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps(paper.to_dict()), encoding="utf-8")
    fixture = {"annotation": "synthetic unit test", "cases": [
        {"split": "holdout", "anchors": [anchor]}, {"split": "holdout", "anchors": [anchor]}]}
    definition = "Graph Neural Network (GNN)"
    offset = page.index(definition)
    definition_anchor = {"page": 1, "start": offset, "end": offset + len(definition),
                         "text_sha256": hashlib.sha256(definition.encode()).hexdigest()}
    gold = {"version": 1, "papers": [{"source_id": sid, "parser": document_parser_identity(document),
        "labels": {
            "entities": {"complete": True, "items": [
                {"key": ["method", "Graph Neural Network"], "anchors": [definition_anchor]}]},
            "aliases": {"complete": True, "items": [
                {"key": ["method", "GNN", "Graph Neural Network"], "anchors": [definition_anchor]}]},
            "relations": {"complete": False, "items": [
                {"key": ["paper", sid, "USES_METHOD", "method", "Graph Neural Network"], "anchors": [anchor]}]},
        }}]}
    return fixture, gold, cache, raw


def test_offline_benchmark_aliases_and_source_support(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    fixture, gold, cache, raw = make_snapshot(a, with_alias=False)
    make_snapshot(b, with_alias=True)
    before = {p: p.read_bytes() for p in (cache, raw)}
    baseline, improved = evaluate(a, fixture, gold), evaluate(b, fixture, gold)
    assert baseline["label_metrics"]["entities"]["precision"] == .5
    assert improved["label_metrics"]["entities"]["f1"] == 1
    assert baseline["label_metrics"]["aliases"]["recall"] == 0
    assert improved["label_metrics"]["aliases"]["f1"] == 1
    assert improved["label_metrics"]["relations"]["recall"] == 1
    assert improved["label_metrics"]["relations"]["precision"] is None
    assert improved["reference_anchor_coverage"]["holdout"]["supported_claims"]["recall"] == 1
    assert len(reference_anchors(fixture)["all"]) == 1
    assert all(p.read_bytes() == old for p, old in before.items())
    assert not (a / "data" / "claims").exists()
    assert template(fixture)["papers"][0]["labels"]["entities"] == {"complete": False, "items": []}
    assert evaluate(b, fixture)["label_metrics"] == {}
    raw.write_text("changed")
    with pytest.raises(ValueError, match="Missing or changed original"):
        evaluate(a, fixture, gold)


def test_invalid_reference_is_never_a_missed_prediction(tmp_path):
    fixture, gold, *_ = make_snapshot(tmp_path / "lib", with_alias=True)
    gold["papers"][0]["labels"]["entities"]["items"][0]["anchors"][0]["text_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="Invalid reference anchor"):
        evaluate(tmp_path / "lib", fixture, gold)
    assert metric({"x"}, {"x"}, False)["f1"] is None
