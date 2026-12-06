"""Source-bound local names, shared scientific predicates, and offline diagnostics."""
import copy
import hashlib
import json

from researchwiki.app import ingest
from researchwiki.config import load_config
from researchwiki.extraction.document_knowledge import (
    META_KEY, find_document_aliases, knowledge_diagnostics, record_document_aliases,
    resolve_paper_entity, validated_document_aliases,
)
from researchwiki.extraction.prompts import DEEP_EXTRACTION_SYSTEM
from researchwiki.graph.research import project_research_graph
from researchwiki.graph.roles import LABELS, claim_endpoints, claim_relations
from researchwiki.index.database import Database
from researchwiki.models import EntityMention, Page, ParsedDocument, StructuredPaper, claim_relation_key
from researchwiki.relations import RELATION_SCHEMA, ENTITY_RELATION_TYPES, allowed_relation
from researchwiki.verification.claims import (
    VERIFIER_VERSION, content_digest, factual_extraction_payload,
)
from researchwiki.wiki.entities import EntityRegistry


def paper_with(*names):
    return StructuredPaper(title="A Study of Graph Encoding", methods=[EntityMention(n) for n in names])


def document(text):
    return ParsedDocument(text=text, pages=[Page(1, text)])


def test_document_definition_is_local_and_preserves_claim_digest():
    paper = paper_with("Graph Neural Network", "GNN")
    claim = {"statement": "We use GNN to encode the graph.", "claim_type": "method",
             "entities": [{"type": "method", "name": "GNN"}]}
    paper.claims = [claim]
    before = copy.deepcopy(factual_extraction_payload(paper))
    original = document("We use a Graph Neural Network (GNN).\n\nWe use GNN to encode the graph.")
    aliases = record_document_aliases(paper, original)
    assert len(aliases) == 1
    anchor = aliases[0]["evidence"]
    assert original.text[anchor["char_start"]:anchor["char_end"]] == anchor["quote"]
    assert factual_extraction_payload(paper) == before
    assert paper.claims == [claim]
    assert [m.name for m in paper.methods] == ["Graph Neural Network", "GNN"]
    assert validated_document_aliases(paper, original) == tuple(aliases)
    assert not validated_document_aliases(paper, document("Changed text."))

    registry = EntityRegistry()
    resolve = lambda kind, name: resolve_paper_entity(registry, aliases, kind, name)
    short = resolve("method", "GNN")
    long = resolve("method", "Graph Neural Network")
    assert short["canonical_id"] == long["canonical_id"]
    assert "GNN" in short["local_aliases"] and "GNN" not in short["aliases"]
    assert registry.resolve("method", "GNN")["canonical_id"] != long["canonical_id"]
    assert resolve("dataset", "GNN")["canonical_id"] != long["canonical_id"]

    approved = {**claim, "verification": {
        "status": "supported", "method": "deterministic_extractive",
        "verifier_version": VERIFIER_VERSION, "context_integrity": "complete",
    }}
    endpoints = claim_endpoints(approved, resolve)
    assert (None, long["canonical_id"], "USES_METHOD") in claim_relations(approved, claim["statement"], endpoints)


def test_aliases_do_not_cross_papers_or_override_global_alias_policy():
    first = paper_with("Graph Neural Network", "GNN")
    second = paper_with("Gaussian Noise Network", "GNN")
    a = find_document_aliases(first, document("Graph Neural Network (GNN)."))
    b = find_document_aliases(second, document("Gaussian Noise Network (GNN)."))
    registry = EntityRegistry()
    assert resolve_paper_entity(registry, a, "method", "GNN")["canonical_id"] != (
        resolve_paper_entity(registry, b, "method", "GNN")["canonical_id"])
    declared = EntityRegistry([{"type": "method", "name": "Gaussian Noise Network", "aliases": ["GNN"]}])
    assert resolve_paper_entity(declared, a, "method", "GNN")["canonical_id"] == (
        declared.resolve("method", "Gaussian Noise Network")["canonical_id"])
    assert resolve_paper_entity(declared, a, "method", "GNN")["canonical_id"] != (
        declared.resolve("method", "Graph Neural Network")["canonical_id"])


def test_ambiguous_unstated_variant_reference_and_basic_names_not_merged():
    paper = paper_with("Graph Neural Network", "Gaussian Noise Network", "GNN")
    assert not find_document_aliases(paper, document(
        "Graph Neural Network (GNN). Gaussian Noise Network (GNN)."))
    assert not find_document_aliases(paper, document("Graph Neural Network and GNN are compared."))
    assert not find_document_aliases(paper, document("References\nGraph Neural Network (GNN)."))
    assert not find_document_aliases(paper_with("Graph Neural Network", "GNN-2"),
                                     document("Graph Neural Network (GNN-2)."))
    paper.extraction_mode = "basic"
    assert not find_document_aliases(paper, document("Graph Neural Network (GNN)."))


def test_shared_relation_contract_and_diagnostic_boundaries():
    for predicate, kind in ENTITY_RELATION_TYPES.items():
        assert allowed_relation(predicate, kind, kind)
        assert predicate in DEEP_EXTRACTION_SYSTEM
        assert LABELS[predicate] == RELATION_SCHEMA[predicate].label
        assert not allowed_relation(predicate, "paper", kind)
    assert allowed_relation("TESTED_ON", "paper", "dataset")
    assert not allowed_relation("TESTED_ON", "method", "dataset")
    assert not claim_relation_key({"subject": "A", "predicate": "UNKNOWN", "object": "B"})
    paper = paper_with("AlphaNet", "BetaNet")
    paper.source_hash = "a" * 64
    paper.methodology = "An encoding method."
    paper.claims = [{"statement": "We use AlphaNet to encode the graph.", "claim_type": "method"}]
    result = knowledge_diagnostics(paper)
    assert {r["key"]: r["state"] for r in result["items"]}["method"] == "pending"
    relation = next(r for r in result["items"] if r["key"] == "method_relations")
    assert relation["state"] == "unrecorded" and relation["focus"] == "method"
    assert "不必然" in relation["hint"]
    assert next(r for r in result["items"] if r["key"] == "limitations")["focus"] == ""
    approved = {**paper.claims[0], "verification": {
        "status": "supported", "method": "deterministic_extractive",
        "verifier_version": VERIFIER_VERSION, "context_integrity": "complete",
    }}
    bundle = {"source_id": paper.source_hash,
              "extraction_digest": content_digest(factual_extraction_payload(paper)),
              "claims": [approved]}
    assert next(r for r in knowledge_diagnostics(paper, bundle)["items"] if r["key"] == "method")["state"] == "recorded"
    paper.methodology = "A changed extraction."
    assert next(r for r in knowledge_diagnostics(paper, bundle)["items"] if r["key"] == "method")["state"] == "pending"
    paper.extraction_mode = "basic"
    assert knowledge_diagnostics(paper)["items"] == []


def test_alias_projection_keeps_one_method_page_and_original_relation(tmp_path):
    text = ("A Study of Graph Encoding\n\n"
            "Abstract: This paper studies graph representation learning.\n\n"
            "3 Method\n\nWe introduce Graph Neural Network (GNN).\n\n"
            "We use GNN to encode the graph.")
    statement = "We use GNN to encode the graph."
    class Model:
        enabled = True
        def structured(self, system, user):
            return {
                "title": "A Study of Graph Encoding",
                "research_problem": "Graph representation learning",
                "methodology": "Graph encoding",
                "methods": [{"name": "Graph Neural Network", "description": "A graph encoder."},
                            {"name": "GNN", "role": "Graph encoding"}],
                "claims": [{"statement": statement, "claim_type": "method",
                            "entities": [{"type": "method", "name": "GNN"}],
                            "evidence": {"quote": statement}}],
            }

    source = tmp_path / "study.txt"
    source.write_text(text, encoding="utf-8")
    config = load_config(tmp_path)
    result = ingest(config, source, quality_mode="standard", llm_client=Model())
    assert result["status"] == "indexed", result
    sid = hashlib.sha256(text.encode()).hexdigest()
    payload = json.loads((tmp_path / "data" / "extractions" / (sid + ".json")).read_text())
    assert payload["extraction_meta"][META_KEY]["aliases"][0]["short"] == "GNN"
    assert payload["claims"][0]["entities"][0]["name"] == "GNN"
    manifest = json.loads((config.wiki_root / "manifest.json").read_text())
    method_pages = [p for p in manifest["pages"] if p["type"] == "method"]
    assert len(method_pages) == 1
    assert method_pages[0]["title"] == "Graph Neural Network"
    db = Database(config.db_path)
    try:
        graph = project_research_graph(db, config.root, center="__all__", wiki_root=config.wiki_root)
        methods = [n for n in graph["nodes"] if n["type"] == "METHOD"]
        assert len(methods) == 1 and methods[0]["original_name"] == "Graph Neural Network"
        relations = [e for e in graph["edges"] if e["relation"] == "USES_METHOD"]
        assert relations and relations[0]["target"] == methods[0]["id"]
        # Edges aggregate all verified supports, including a longer extractive
        # abstract. Ordering by claim ID does not guarantee the atomic claim
        # comes first. Require that exact claim and check every raw locator.
        edge = relations[0]
        assert edge["trust_level"] == "verified"
        bundle = json.loads((tmp_path / "data" / "claims" / (sid + ".json")).read_text())
        atomic, = [c for c in bundle["claims"] if c["claim_type"] == "method"
                   and c["statement"] == statement]
        assert atomic["verification"]["status"] == "supported"
        assert atomic["claim_id"] in edge["claim_ids"]
        assert any(e["evidence_text"] == statement and atomic["claim_id"] in e["claim_ids"]
                   for e in edge["evidence_items"])
        for evidence in edge["evidence_items"]:
            assert evidence["source_id"] == sid
            assert evidence["page_number"] == 1
            assert evidence["source_hash_verified"]
            assert text[evidence["char_start"]:evidence["char_end"]] == evidence["evidence_text"]
    finally:
        db.close()


def test_anchored_number_variants_replay_old_proofs_without_factual_mutation():
    plural = "Bottom-Up graph convolutional Networks"
    singular = "Bottom-Up Graph Convolutional Network"
    abbreviation = "BU-GCN"
    combined = singular + " (" + abbreviation + ")"
    original = document("We introduce " + plural + " (BU-GCN) to encode the replies.")
    paper = paper_with(plural, abbreviation, combined, singular+" v2", "Top-Down Graph Convolutional Network")
    before = copy.deepcopy(factual_extraction_payload(paper))
    current, = record_document_aliases(paper, original)
    assert set(current["number_spellings"]) == {singular, combined}
    snapshot = copy.deepcopy(current)
    del snapshot["number_spellings"]
    paper.extraction_meta[META_KEY]["aliases"] = [snapshot]
    historical = validated_document_aliases(paper, original)
    registry = EntityRegistry()
    resolve = lambda n: resolve_paper_entity(registry, historical, "method", n)["canonical_id"]
    assert resolve(singular) == resolve(combined) == resolve(plural) == resolve(abbreviation)
    assert resolve(singular+" v2") != resolve(singular)
    assert resolve("Top-Down Graph Convolutional Network") != resolve(singular)
    assert resolve_paper_entity(registry, historical, "dataset", singular)["canonical_id"] != resolve(singular)
    assert resolve_paper_entity(registry, [], "method", combined)["canonical_id"] != resolve(singular)
    assert factual_extraction_payload(paper) == before and paper.extraction_meta[META_KEY]["aliases"] == [snapshot]
    snapshot["evidence"]["quote"] = "tampered"
    assert not validated_document_aliases(paper, original)


def test_local_number_variants_respect_competing_expansions_and_manual_policy():
    short = "GNN"
    long = "Graph Neural Networks"
    form = "Graph Neural Network (GNN)"
    paper = paper_with(long, short, form)
    assert not find_document_aliases(paper, document(long+" (GNN). Gaussian Noise Network (GNN)."))
    aliases = find_document_aliases(paper, document("We use "+long+" (GNN)."))
    policy = EntityRegistry([{"type":"method","name":"Unrelated Canonical Entity","aliases":[form]}])
    assert resolve_paper_entity(policy, aliases, "method", form)["name"] == "Unrelated Canonical Entity"
    assert resolve_paper_entity(policy, aliases, "method", short)["name"] == long
    foreign = paper_with(long, short, form, "Graph Neural Network (GNE)")
    assert "number_spellings" not in find_document_aliases(foreign, document(long+" (GNN)."))[0]
    outside = document("We use "+long+".\nReferences\n"+long+" (GNN).")
    assert not find_document_aliases(paper, outside)
    # A terminal s in a model identifier is not a plural clinical/scientific noun.
    opaque = paper_with("Sparse Layer Pruning", "SLP", "Sparse Layers Pruning (SLP)")
    assert not find_document_aliases(opaque, document("Sparse Layer Pruning (SLP)."))[0].get("number_spellings")
