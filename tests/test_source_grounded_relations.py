"""Directed scientific predicates and local citations carry their own evidence."""
import hashlib
import json

import pytest

from researchwiki.verification.claims import VERIFIER_VERSION
from researchwiki.graph.research import project_research_graph
from researchwiki.graph.roles import paper_roles
from researchwiki.index.database import Database


@pytest.fixture
def library(tmp_path):
    db = Database(tmp_path / "data" / "researchwiki.db")
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    def page(kind, title, text="", extra_front=""):
        source_id = hashlib.sha256(text.encode()).hexdigest()
        raw = tmp_path / (source_id + ".txt")
        if text:
            raw.write_text(text)
            db.register_source(source_id, str(raw), str(raw), "text/plain", raw.stat().st_size)
        path = wiki / (title + ".md")
        front = "---\ntitle: " + title + "\ntype: " + kind + "\n"
        if text:
            front += "source_hash: " + source_id + "\n" + extra_front.replace("$HASH", source_id)
        content = front + "---\n"
        path.write_text(content)
        pk = db.conn.execute("INSERT INTO wiki_pages(title,type,path) VALUES(?,?,?)",
                             (title, kind, str(path))).lastrowid
        db.conn.execute("INSERT INTO chunks(page_id,content) VALUES(?,?)", (pk, content))
        db.conn.commit()
        return pk, source_id, raw
    def graph():
        value = project_research_graph(db, tmp_path, center="__all__")
        names = {n["id"]: n["original_name"] for n in value["nodes"]}
        return {(names[e["source"]], e["relation"], names[e["target"]]): e for e in value["edges"]}
    yield db, page, graph, wiki
    db.close()


@pytest.mark.parametrize("text", ["Prior work uses BERT.", "We might use BERT.",
    "If we use BERT, the results vary.", "We do not use BERT.", "We use BERT-base.",
    "We use BERT v2.", "We use BERT++.", "We propose BERT as a baseline.", "We present BERT results.",
    "我们使用 BERT 吗？",
    "An earlier study writes that we use BERT."])
def test_mention_or_variant_does_not_assert_method_use(text):
    assert not paper_roles(text, "method", "BERT")


def test_reviewed_roles_bind_both_endpoints_and_direction(library):
    db, page, graph, wiki = library
    names = {"SentinelNet": "method", "BaselineNet": "method",
             "Sentiment Analysis": "topic", "Aspect Mining": "topic"}
    claims = [
        ("We propose SentinelNet.", ["SentinelNet"]),
        ("This work uses BaselineNet.", ["BaselineNet"]),
        ("We compare SentinelNet against BaselineNet.", ["SentinelNet", "BaselineNet"]),
        ("We study Aspect Mining.", ["Aspect Mining"]),
        ("SentinelNet extends BaselineNet.", ["SentinelNet", "BaselineNet"]),
        ("SentinelNet is a variant of BaselineNet.", ["SentinelNet", "BaselineNet"]),
        ("Aspect Mining is a subtopic of Sentiment Analysis.", ["Aspect Mining", "Sentiment Analysis"]),
        ("BaselineNet extends SentinelNet.", ["BaselineNet"]),  # missing second endpoint in approved Claim
    ]
    text = "Title: An Aspect Mining Study\n" + "\n".join(sentence for sentence, _ in claims)
    pk, source_id, raw = page("paper", "An Aspect Mining Study", text)
    for name, kind in names.items():
        target, *_ = page(kind, name)
        db.conn.execute("INSERT INTO links VALUES(?,?,?)", (pk, target, "LINKS_TO"))
    db.conn.commit()
    records = []
    for i, (statement, entities) in enumerate(claims):
        start = text.index(statement)
        records.append({"claim_id": f"claim:{i}", "source_id": source_id, "statement": statement,
                        "entities": [{"type": names[name], "name": name} for name in entities],
                        "verification": {"status": "supported", "method": "deterministic_extractive",
                             "verifier_version": VERIFIER_VERSION, "context_integrity": "complete"},
                        "evidence": {"page_number": 1, "char_start": start,
                                     "char_end": start + len(statement), "quote": statement}})
    (wiki / "manifest.json").write_text(json.dumps({"pages": [
        {"type": "paper", "sources": [source_id], "claims": records}]}))
    verified = {key: edge for key, edge in graph().items() if edge["trust_level"] == "verified"}
    assert set(verified) == {
        ("An Aspect Mining Study", "PROPOSES_METHOD", "SentinelNet"),
        ("An Aspect Mining Study", "USES_METHOD", "BaselineNet"),
        ("An Aspect Mining Study", "COMPARES_METHOD", "SentinelNet"),
        ("An Aspect Mining Study", "COMPARES_METHOD", "BaselineNet"),
        ("An Aspect Mining Study", "STUDIES_TOPIC", "Aspect Mining"),
        ("SentinelNet", "IMPROVES_METHOD", "BaselineNet"), ("SentinelNet", "VARIANT_OF", "BaselineNet"),
        ("Aspect Mining", "SUBTOPIC_OF", "Sentiment Analysis"),
    }
    for edge in verified.values():
        item, = edge["evidence_items"]
        assert item["claim_ids"] == edge["claim_ids"] and item["source_id"] == source_id
        assert text[item["char_start"]:item["char_end"]] == item["evidence_text"]
    raw.write_text("Changed source")
    assert all(e["trust_level"] != "verified" for e in graph().values())


@pytest.mark.parametrize("identity", ["pdf_doi", "publisher", "exact_title"])
def test_only_explicit_bibliography_matches_live_uploaded_work(library, identity):
    db, page, graph, _ = library
    title = "Evidence Based Sentiment Classification"
    doi = "10.1234/acl.2024.1"
    target_text = "Title: " + title + "\n"
    if identity == "pdf_doi":
        target_text += "DOI: " + doi + "\n"
    extra = ("doi: " + doi + "\ndoi_source: publisher_catalog\ndoi_source_hash: $HASH\n"
             if identity == "publisher" else "")
    _, target, _ = page("paper", title, target_text + "Abstract\nArticle.", extra)
    item = doi if identity != "exact_title" else "Evidence Based Senti-\nment Classification"
    citing = ("Title: Cross Corpus Analysis\nAbstract\nWe mention " + title + ".\n"
              "References\n[1] Authors (2023). " + item + ". In Proc. ACL.\n"
              "[2] Another unuploaded paper.\nAppendix A\n")
    _, source, raw = page("paper", "Cross Corpus Analysis", citing)
    edges = graph()
    edge, = edges.values()
    assert edge["relation"] == "CITES_PAPER" and edge["relation_origin"] == "reference_match"
    assert edge["claim_ids"] == [] and "claim_id" not in edge and edge["trust_level"] == "verified"
    assert edge["citation_basis"] == ("exact_title" if identity == "exact_title" else "doi")
    evidence, = edge["evidence_items"]
    assert evidence["source_id"] == source and evidence["parser_version"]
    assert evidence["evidence_text"] == citing[evidence["char_start"]:evidence["char_end"]] == item
    db.mark_source_deleted(target)
    assert graph() == {}
    db.conn.execute("UPDATE sources SET deleted_at=NULL WHERE id=?", (target,))
    db.conn.commit()
    raw.write_text("Changed source")
    assert graph() == {}


def test_body_longer_titles_other_versions_and_untrusted_doi_do_not_link(library):
    _, page, graph, _ = library
    target = "Evidence Based Sentiment Classification"
    page("paper", target, "Title: " + target,
         "year: 2023\ndoi: 10.1234/forged\ndoi_source: publisher_catalog\ndoi_source_hash: unauthenticated\n")
    source = ("Title: Cross Corpus Analysis\nAn introduction. " + target + ".\nReferences\n"
              "[1] Authors. " + target + ": An Extension. In ACL.\n"
              "[2] Authors. Extensions of " + target + ". In ACL.\n"
              "[3] Private note. doi:10.1234/forged.\n"
              "[4] Authors. 2020b. " + target + ". CoRR, abs/2003.00001\n"
              "A\nMore Examples\n[5] Authors. " + target + ". In ACL.")
    page("paper", "Cross Corpus Analysis", source)
    assert graph() == {}


@pytest.mark.parametrize(("sentence", "relation"), [
    ("Nova builds on GCN.", "BASED_ON"),
    ("We base Nova on GCN.", "BASED_ON"),
    ("Nova is an improved version of GCN.", "IMPROVES_METHOD"),
    ("Nova is a variant of GCN.", "VARIANT_OF"),
    ("Nova 以 GCN 为基础。", "BASED_ON"),
    ("Nova includes GCN.", "HAS_COMPONENT"),
    ("GCN is a core component of Nova.", "HAS_COMPONENT"),
    ("Nova 由 GCN 组成。", "HAS_COMPONENT"),
    ("Nova combines Attention with GCN.", "COMBINES_METHOD"),
    ("Nova 融合了 Attention 与 GCN。", "COMBINES_METHOD"),
    ("Attention is built on Nova. We evaluate GCN.", ""),
    ("Prior work claims that Nova builds on GCN.", ""),
    ("Nova is based on GCN according to a cited paper.", ""),
    ("If deployed, Nova might combine Attention with GCN.", ""),
    ("Nova is not based on GCN.", ""),
    ("Nova is based on GCN-v2.", ""),
    ("Nova is based on GCN predictions.", ""),
    ("We compare Nova against GCN.", ""),
])
def test_explicit_method_predicates_have_the_reviewed_direction(sentence, relation):
    from researchwiki.graph.roles import entity_relation
    assert entity_relation(sentence, "method", "Nova", "GCN", ["Attention"]) == relation
    assert not entity_relation(sentence, "method", "GCN", "Nova", ["Attention"])


def test_shared_wiki_and_graph_predicate_is_revoked_per_source(library):
    from types import SimpleNamespace
    from researchwiki.wiki.applications import _roles
    from researchwiki.wiki.entities import load_entity_registry

    db, page, graph, wiki = library
    workspace = wiki.parent
    ledger = workspace / "data" / "claims"
    ledger.mkdir(parents=True)
    sentence = "Nova builds on Encoder."
    records, pages, sources = [], [], []
    for title in ("First study", "Second study"):
        text = title + "\n" + sentence
        _, sid, _ = page("paper", title, text)
        sources.append(sid)
        record = {"source_id": sid, "claim_id": "claim:" + sid, "statement": sentence,
                  "attributes": {"subject": "Nova", "predicate": "BASED_ON", "object": "Encoder"},
                  "entities": [{"type": "method", "name": name} for name in ("Nova", "Encoder")],
                  "verification": {"status": "supported", "method": "deterministic_extractive",
                                   "verifier_version": VERIFIER_VERSION, "context_integrity": "complete"},
                  "evidence": {"source_id": sid, "page_number": 1, "char_start": len(title) + 1,
                               "char_end": len(text), "quote": sentence}}
        records.append(record)
        (ledger / (sid + ".json")).write_text(json.dumps({"source_id": sid, "claims": [record]}))
        pages.append({"type": "paper", "sources": [sid], "claims": [record]})
    for name in ("Nova", "Encoder"):
        page("method", name)
        pages.append({"type": "method", "path": "wiki/" + name + ".md", "sources": sources})
    (wiki / "manifest.json").write_text(json.dumps({"pages": pages}))

    key = ("Nova", "BASED_ON", "Encoder")
    edge = graph()[key]
    assert edge["label"] == "基于"
    assert edge["trust_level"] == "verified"
    assert {s["source_id"] for s in edge["evidence_items"]} == set(sources)
    assert {r["claim_id"] for r in records} == set(edge["claim_ids"])
    assert ("Nova", "IMPROVES_METHOD", "Encoder") not in graph()

    registry = load_entity_registry(workspace, wiki_root=wiki)
    pairs = [(SimpleNamespace(source_id=s, document=SimpleNamespace(parser_id="text", parser_version="1", quality={})), c)
             for s, c in zip(sources, records)]
    for name in ("Nova", "Encoder"):
        spec = {"type": "method", "id": registry.resolve("method", name)["canonical_id"], "claims": pairs}
        assert _roles(spec, registry) == {s: {"Nova 基于 Encoder": i} for i, s in enumerate(sources, 1)}

    revoked = {**records[0], "verification": {"status": "contradicted"}}
    (ledger / (sources[0] + ".json")).write_text(json.dumps({"source_id": sources[0], "claims": [revoked]}))
    edge = graph()[key]
    assert [s["source_id"] for s in edge["evidence_items"]] == [sources[1]]
    db.mark_source_deleted(sources[1])
    assert key not in graph()


@pytest.mark.parametrize(("sentence", "attrs", "reviewed"), [
    ("Nova builds on GCN.", {"subject": "GCN", "predicate": "BASED_ON", "object": "Nova"}, "Nova builds on GCN."),
    ("Nova builds on GCN.", {"subject": "Nova", "predicate": "IMPROVES_METHOD", "object": "GCN"}, "Nova builds on GCN."),
    ("GCN extends Nova.", {}, "Nova extends GCN."),
    ("Prior work says Nova builds on GCN.", {}, "Nova builds on GCN."),
])
def test_structured_assertion_cannot_reverse_or_invent_the_quoted_relation(sentence, attrs, reviewed):
    from researchwiki.graph.roles import claim_relations
    claim = {"statement": reviewed, "attributes": attrs,
             "verification": {"status": "supported", "method": "deterministic_extractive",
                              "context_integrity": "complete", "verifier_version": VERIFIER_VERSION}}
    assert not claim_relations(claim, sentence, [(name, "method", name) for name in ("Nova", "GCN")])


def test_named_components_in_wrapped_pdf_list_remain_distinct():
    from researchwiki.graph.roles import claim_relations

    quote = ("Our Delta-NET consists of two com-\nponents: a Top-Down Graph Network (TD-\nNET) "
             "and a Bottom-Up Graph Network (BU-\nNET).")
    statement = quote.replace("com-\nponents", "components").replace("-\nNET", "-NET")
    endpoints = [(name, "method", name) for name in ("Delta-NET", "TD-NET", "BU-NET", "TDNET")]
    claim = {"statement": statement,
             "verification": {"status": "supported", "method": "deterministic_extractive",
                              "context_integrity": "complete", "verifier_version": VERIFIER_VERSION}}
    assert claim_relations(claim, quote, endpoints) == {
        ("Delta-NET", "TD-NET", "HAS_COMPONENT"), ("Delta-NET", "BU-NET", "HAS_COMPONENT")}
    claim["attributes"] = {"subject": "Delta-NET", "predicate": "HAS_COMPONENT", "object": "BU-NET"}
    assert claim_relations(claim, quote, endpoints) == {("Delta-NET", "BU-NET", "HAS_COMPONENT")}


@pytest.mark.parametrize("text", [
    "Nova combines Alpha with Beta and compares Gamma against the baseline.",
    "Nova is a variant of Alpha and is compared to Gamma.",
    "Nova contains Gamma as a baseline.",
    "Nova includes Gamma in its experiments.",
    "Nova includes two components: Alpha and Beta. We also compare Gamma.",
])
def test_other_predicates_and_comparison_lists_do_not_imply_membership(text):
    from researchwiki.graph.roles import entity_relation
    assert not entity_relation(text, "method", "Nova", "Gamma", ["Alpha", "Beta"])


def test_nonactive_first_component_does_not_mask_a_declared_second_component(library):
    db, page, graph, wiki = library
    text = "Orbit combines Inactive with Attention."
    pk, sid, _ = page("paper", "Alignment", text)
    for method in ("Orbit", "Attention"):
        target, *_ = page("method", method)
        db.conn.execute("INSERT INTO links VALUES(?,?,?)", (pk, target, "LINKS_TO"))
    db.conn.commit()
    claim = {"statement": text, "claim_id": "claim:a", "source_id": sid,
             "attributes": {"subject": "Orbit", "predicate": "COMBINES_METHOD", "object": "Attention"},
             "entities": [{"type": "method", "name": n} for n in ("Orbit", "Inactive", "Attention")],
             "verification": {"status": "supported", "method": "deterministic_extractive",
                              "context_integrity": "complete", "verifier_version": VERIFIER_VERSION},
             "evidence": {"source_id": sid, "quote": text, "page_number": 1, "char_start": 0, "char_end": len(text)}}
    (wiki / "manifest.json").write_text(json.dumps({"pages": [
        {"type": "paper", "sources": [sid], "claims": [claim]}]}))
    assert ("Orbit", "COMBINES_METHOD", "Attention") in graph()
    assert all("Inactive" not in key for key in graph())


def test_claim_aliases_bind_to_existing_typed_identity_without_merging_variants(tmp_path):
    from researchwiki.graph.roles import claim_endpoints, claim_relations
    from researchwiki.wiki.entities import load_entity_registry

    registry = load_entity_registry(tmp_path, wiki_root=tmp_path / "wiki")
    claim = {"statement": "Nova incorporates Low-Rank Adaptation.",
             "attributes": {"subject": "Nova", "predicate": "HAS_COMPONENT", "object": "LoRA"},
             "entities": [{"type": "method", "name": name} for name in ("Nova", "LoRA")],
             "verification": {"status": "supported", "method": "deterministic_extractive",
                              "context_integrity": "complete", "verifier_version": VERIFIER_VERSION}}
    endpoints = claim_endpoints(claim, registry.resolve)
    nova = registry.resolve("method", "Nova")["canonical_id"]
    lora = registry.resolve("method", "LoRA")["canonical_id"]
    assert claim_relations(claim, "Nova contains LoRA.", endpoints) == {(nova, lora, "HAS_COMPONENT")}
    assert not claim_relations(claim, "Nova contains LoRA-v2.", endpoints)
