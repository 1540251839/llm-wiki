"""Research graph trust is a relation contract, not an appearance heuristic."""
import copy
import hashlib
import json
from urllib.parse import parse_qs, urlparse

import pytest

from researchwiki.verification.claims import VERIFIER_VERSION
from researchwiki.graph.research import project_research_graph
from researchwiki.index.database import Database


@pytest.fixture
def library(tmp_path):
    database = Database(tmp_path / "data" / "researchwiki.db")
    text = "We tested on DemoSet.\nWe trained on DemoSet."
    raw = tmp_path / "source.txt"
    raw.write_text(text, encoding="utf-8")
    source_id = hashlib.sha256(raw.read_bytes()).hexdigest()
    database.register_source(source_id, str(raw), str(raw), "text/plain", raw.stat().st_size)
    ids, paths = {}, {}
    for key, kind, title in (
        ("paper", "paper", "An Evidence Study"),
        ("other", "paper", "Another Study"),
        ("method", "method", "MethodA"),
        ("dataset", "dataset", "DemoSet"),
        ("topic", "topic", "Evidence Retrieval"),
        ("isolated", "method", "Isolated Method"),
    ):
        path = tmp_path / "wiki" / (kind + "s") / (key + ".md")
        path.parent.mkdir(parents=True, exist_ok=True)
        content = "---\ntitle: " + title + "\ntype: " + kind + "\n"
        if kind == "paper":
            content += "source_hash: " + (source_id if key == "paper" else "b" * 64) + "\n"
        content += "---\n"
        path.write_text(content, encoding="utf-8")
        cursor = database.conn.execute("INSERT INTO wiki_pages(title,type,path) VALUES(?,?,?)",
                                       (title, kind, str(path)))
        ids[key], paths[key] = cursor.lastrowid, path.relative_to(tmp_path).as_posix()
        database.conn.execute("INSERT INTO chunks(page_id,content) VALUES(?,?)", (ids[key], content))
    for source, target in (("paper", "method"), ("paper", "dataset"),
                           ("paper", "topic"), ("other", "topic")):
        database.conn.execute("INSERT INTO links VALUES(?,?,?)", (ids[source], ids[target], "LINKS_TO"))
    database.conn.commit()
    quote = text.splitlines()[0]
    claim = {"source_id": source_id, "claim_id": "claim:testing",
             "verification": {"status": "supported", "method": "deterministic_extractive",
                              "verifier_version": VERIFIER_VERSION, "context_integrity": "complete"},
             "entities": [{"type": "dataset", "name": "DemoSet"}],
             "evidence": {"source_id": source_id, "page_number": 1,
                          "char_start": 0, "char_end": len(quote), "quote": quote}}
    manifest = {"pages": [
        {"type": "paper", "path": paths["paper"], "sources": [source_id], "claims": []},
        *({"type": kind, "path": paths[kind], "sources": [source_id]}
          for kind in ("method", "dataset", "topic")),
    ]}
    bundle = {"database": database, "root": tmp_path, "manifest": manifest,
              "manifest_path": tmp_path / "wiki" / "manifest.json", "source_id": source_id,
              "raw": raw, "ids": ids, "claim": claim}
    try:
        yield bundle
    finally:
        database.close()


def project(library):
    library["manifest_path"].write_text(json.dumps(library["manifest"]), encoding="utf-8")
    return project_research_graph(library["database"], library["root"], center="__all__")


def dataset_edges(graph):
    node = next(node for node in graph["nodes"] if node["original_name"] == "DemoSet")
    return [edge for edge in graph["edges"] if edge["target"] == node["id"]]


def test_wiki_associations_are_explicitly_unverified_even_when_links_exist(library):
    graph = project(library)
    assert len(graph["edges"]) == 4
    assert graph["trust_counts"] == {"extracted": 4}
    assert all(edge["relation"] == edge["semantic"] for edge in graph["edges"])
    for edge in graph["edges"]:
        assert edge["trust_level"] == "extracted"
        assert edge["verification_status"] == "pending_review"
        assert edge["relation_origin"] == "wiki_link"
        assert edge["claim_ids"] == edge["evidence_refs"] == edge["evidence_items"] == []
        assert "evidence" not in edge


def test_supported_relation_has_unique_parser_bound_evidence_without_private_paths(library):
    claim = library["claim"]
    library["manifest"]["pages"][0]["claims"] = [claim, copy.deepcopy(claim),
        {**copy.deepcopy(claim), "claim_id": "claim:another-review"}]
    before = library["database"].conn.total_changes
    graph = project(library)
    assert library["database"].conn.total_changes == before
    edges = dataset_edges(graph)
    assert len(edges) == 1
    edge = edges[0]
    assert edge["relation"] == "TESTED_ON"
    assert edge["trust_level"] == "verified" and edge["verification_status"] == "supported"
    assert edge["relation_origin"] == "verified_claim"
    assert edge["claim_ids"] == ["claim:testing", "claim:another-review"]
    assert len(edge["evidence_items"]) == len(edge["evidence_refs"]) == 1
    evidence = edge["evidence_items"][0]
    assert evidence["claim_ids"] == edge["claim_ids"]
    assert evidence["source_hash_verified"] is True
    assert evidence["parser_id"] == "text" and evidence["parser_version"]
    assert evidence["evidence_text"] == claim["evidence"]["quote"]
    query = parse_qs(urlparse(evidence["evidence_url"]).query)
    assert query["parser_id"] == [evidence["parser_id"]]
    assert query["parser_version"] == [evidence["parser_version"]]
    assert evidence["evidence_ref"] == edge["evidence_refs"][0]
    assert str(library["root"]) not in json.dumps(graph)


@pytest.mark.parametrize("invalid", ["wrong_span", "wrong_claim_source", "wrong_span_source",
                                     "pending", "wrong_parser", "source_changed", "wrong_entity"])
def test_bad_or_unapproved_evidence_never_upgrades_navigation(library, invalid):
    claim = copy.deepcopy(library["claim"])
    if invalid == "wrong_span":
        claim["evidence"]["char_start"] = 1
    elif invalid == "wrong_claim_source":
        claim["source_id"] = "b" * 64
    elif invalid == "wrong_span_source":
        claim["evidence"]["source_id"] = "b" * 64
    elif invalid == "pending":
        claim["verification"]["status"] = "pending_review"
    elif invalid == "wrong_parser":
        claim["evidence"]["parser_version"] = "obsolete-parser-version"
    elif invalid == "source_changed":
        library["raw"].write_text("Replacement source text.", encoding="utf-8")
    elif invalid == "wrong_entity":
        claim["entities"] = [{"type": "dataset", "name": "AnUnmentionedSet"}]
    library["manifest"]["pages"][0]["claims"] = [claim]
    edge = dataset_edges(project(library))[0]
    assert edge["semantic"] == "MENTIONS_DATASET"
    assert edge["trust_level"] == "extracted"
    assert edge["verification_status"] == "pending_review"
    assert not edge["claim_ids"] and not edge["evidence_refs"]


def test_distinct_verified_roles_are_not_merged_into_one_fact(library):
    training = copy.deepcopy(library["claim"])
    quote = library["raw"].read_text().splitlines()[1]
    training["claim_id"] = "claim:training"
    training["evidence"].update(quote=quote, char_start=len(library["claim"]["evidence"]["quote"]) + 1,
                                char_end=len(library["raw"].read_text()))
    library["manifest"]["pages"][0]["claims"] = [library["claim"], training]
    edges = dataset_edges(project(library))
    assert {edge["semantic"] for edge in edges} == {"TESTED_ON", "TRAINED_ON"}
    assert all(edge["trust_level"] == "verified" for edge in edges)
    assert len({edge["id"] for edge in edges}) == 2


def test_topic_groups_are_real_overlapping_navigation_with_loaded_counts(library):
    graph = project(library)
    group, = graph["topic_groups"]
    by_pk = {node["page_id"]: node["id"] for node in graph["nodes"]}
    assert group["topic_id"] == by_pk[library["ids"]["topic"]]
    assert group["name"] == "Evidence Retrieval"
    assert group["verification_status"] == "navigation_only"
    assert group["basis"] == "existing_topic_associations"
    assert set(group["paper_ids"]) == {by_pk[library["ids"][key]] for key in ("paper", "other")}
    assert by_pk[library["ids"]["method"]] in group["node_ids"]
    assert by_pk[library["ids"]["dataset"]] in group["node_ids"]
    assert by_pk[library["ids"]["isolated"]] not in group["node_ids"]
    limited = project_research_graph(library["database"], library["root"], center="__all__", limit=1)
    group, = limited["topic_groups"]
    assert group["node_count"] == 5
    assert group["visible_node_ids"] == [limited["nodes"][0]["id"]]
    assert group["visible_node_count"] == 1


def test_manifest_fallback_is_pending_and_has_no_fabricated_evidence(library):
    database = library["database"]
    database.conn.execute("DELETE FROM links WHERE source_id=? AND target_id=?",
                          (library["ids"]["paper"], library["ids"]["dataset"]))
    database.conn.commit()
    edge = dataset_edges(project(library))[0]
    assert edge["semantic"] == "EXTRACTED_ASSOCIATION"
    assert edge["trust_level"] == "extracted" and edge["relation_origin"] == "compiler_manifest"
    assert edge["verification_status"] == "pending_review"
    assert edge["claim_ids"] == edge["evidence_refs"] == edge["evidence_items"] == []


def test_graph_declines_supported_claim_until_it_is_reverified(library):
    claim = copy.deepcopy(library["claim"])
    claim["verification"]["verifier_version"] = "source-claims-v2"
    library["manifest"]["pages"][0]["claims"] = [claim]
    assert all(edge["trust_level"] != "verified" for edge in dataset_edges(project(library)))
