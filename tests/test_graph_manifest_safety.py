"""A damaged optional manifest must not erase usable Wiki navigation."""
import copy
import hashlib
import json

import pytest

from researchwiki.verification.claims import VERIFIER_VERSION
from researchwiki.graph.research import project_research_graph
from researchwiki.index.database import Database


@pytest.fixture
def graph_library(tmp_path):
    database = Database(tmp_path / "data" / "researchwiki.db")
    statement = "We tested on DemoSet."
    raw = tmp_path / "source.txt"
    raw.write_text(statement, encoding="utf-8")
    source_id = hashlib.sha256(raw.read_bytes()).hexdigest()
    database.register_source(source_id, str(raw), str(raw), "text/plain", raw.stat().st_size)
    paths, ids = {}, {}
    for key, kind, title in (
        ("paper", "paper", "An Evidence Study"),
        ("other", "paper", "Another Study"),
        ("method", "method", "MethodA"),
        ("dataset", "dataset", "DemoSet"),
        ("topic", "topic", "Evidence Retrieval"),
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
    for target in ("method", "dataset"):
        database.conn.execute("INSERT INTO links VALUES(?,?,?)", (ids["paper"], ids[target], "LINKS_TO"))
    database.conn.commit()
    claim = {"claim_id": "claim:fixture", "verification": {"status": "supported", "method": "deterministic_extractive",
                              "verifier_version": VERIFIER_VERSION, "context_integrity": "complete"},
             "entities": [{"type": "dataset", "name": "DemoSet"}],
             "evidence": {"page_number": 1, "char_start": 0, "char_end": len(statement), "quote": statement}}
    manifest = {"pages": [
        {"type": "paper", "path": paths["paper"], "sources": [source_id], "claims": [claim]},
        *({"type": kind, "path": paths[kind], "sources": [source_id]}
          for kind in ("method", "dataset", "topic")),
    ]}
    manifest_path = tmp_path / "wiki" / "manifest.json"
    try:
        yield database, tmp_path, manifest_path, manifest, ids
    finally:
        database.close()


def _assert_navigation(graph, ids):
    assert {node["page_id"] for node in graph["nodes"]} == set(ids.values())
    by_id = {node["id"]: node["page_id"] for node in graph["nodes"]}
    assert {(by_id[edge["source"]], by_id[edge["target"]], edge["semantic"])
            for edge in graph["edges"]} == {
        (ids["paper"], ids["method"], "REFERENCES_METHOD"),
        (ids["paper"], ids["dataset"], "MENTIONS_DATASET"),
    }
    assert all(edge["verification_status"] == "pending_review" for edge in graph["edges"])
    assert all(edge["trust_level"] == "extracted" for edge in graph["edges"])
    assert all(not edge["claim_ids"] and not edge["evidence_refs"] for edge in graph["edges"])


@pytest.mark.parametrize("manifest", [
    {"pages": None}, None, [], "not an object", 7, True,
    {}, {"pages": {}}, {"pages": "not a list"}, {"pages": 7},
])
def test_invalid_manifest_shapes_preserve_existing_nodes_and_links(graph_library, manifest):
    database, root, path, _, ids = graph_library
    path.write_text(json.dumps(manifest), encoding="utf-8")
    _assert_navigation(project_research_graph(database, root, center="__all__"), ids)


@pytest.mark.parametrize("content", [b'{"pages": [', b"not json", b"\xff"])
def test_unreadable_manifest_preserves_existing_navigation(graph_library, content):
    database, root, path, _, ids = graph_library
    path.write_bytes(content)
    _assert_navigation(project_research_graph(database, root, center="__all__"), ids)


def test_missing_manifest_preserves_existing_navigation(graph_library):
    database, root, _, _, ids = graph_library
    _assert_navigation(project_research_graph(database, root, center="__all__"), ids)


def test_mixed_invalid_records_keep_verified_and_pending_relations_distinct(graph_library):
    database, root, path, manifest, ids = graph_library
    paper = manifest["pages"][0]
    claim = paper["claims"][0]
    paper["claims"] = [None, [], "bad claim", {**claim, "verification": []},
                       {**claim, "entities": None}, {**claim, "evidence": "bad evidence"},
                       {**claim, "claim_id": None},
                       {**claim, "entities": [{"type": "dataset", "name": []}]}, claim]
    source_id = paper["sources"][0]
    manifest["pages"] += [
        None, [], "bad page", 7, {"type": []},
        {"type": "paper", "sources": None, "claims": []},
        {"type": "paper", "sources": [source_id], "claims": "bad claims"},
        {"type": "topic", "path": ["bad path"], "sources": [source_id]},
        {"type": "topic", "path": "\0bad path", "sources": [source_id]},
        {"type": "topic", "path": manifest["pages"][-1]["path"], "sources": source_id},
    ]
    # A valid fallback can coexist with malformed source entries. It cannot
    # invent a paper endpoint, or replace an existing stronger Wiki relation.
    for page in manifest["pages"][1:4]:
        page["sources"] += [None, [], {}, "unknown-source", source_id]
    path.write_text(json.dumps(manifest), encoding="utf-8")
    before, changes = path.read_bytes(), database.conn.total_changes
    graph = project_research_graph(database, root, center="__all__")
    assert {node["page_id"] for node in graph["nodes"]} == set(ids.values())
    assert len(graph["edges"]) == 3
    by_id = {node["id"]: node["page_id"] for node in graph["nodes"]}
    assert all(by_id[edge["source"]] == ids["paper"] for edge in graph["edges"])
    verified = next(edge for edge in graph["edges"] if edge["semantic"] == "TESTED_ON")
    assert verified["verification_status"] == "supported" and verified["evidence"] == claim["evidence"]["quote"]
    pending = next(edge for edge in graph["edges"] if edge["semantic"] == "EXTRACTED_ASSOCIATION")
    assert by_id[pending["target"]] == ids["topic"]
    assert pending["verification_status"] == "pending_review"
    assert "claim_id" not in pending and "evidence" not in pending
    assert database.conn.total_changes == changes and path.read_bytes() == before

    # A well-shaped but wrong source locator must still fail the evidence gate.
    invalid = copy.deepcopy(claim)
    invalid["evidence"]["char_start"] = 1
    paper["claims"] = [invalid]
    path.write_text(json.dumps(manifest), encoding="utf-8")
    degraded = project_research_graph(database, root, center="__all__")
    dataset_edge = next(edge for edge in degraded["edges"] if by_id[edge["target"]] == ids["dataset"])
    assert dataset_edge["semantic"] == "MENTIONS_DATASET"
    assert dataset_edge["verification_status"] == "pending_review"
    assert dataset_edge["trust_level"] == "extracted"
    assert dataset_edge["evidence_refs"] == []
