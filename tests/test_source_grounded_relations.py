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
