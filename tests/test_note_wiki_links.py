"""Explicit note links survive Wiki index turnover and stay out of fact retrieval."""
import hashlib
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from researchwiki.app import ingest, rebuild
from researchwiki.compilation import CompilationService
from researchwiki.config import load_config
from researchwiki.web import create_app


NOTES = "/api/research-notes"


@pytest.fixture
def library(tmp_path, monkeypatch):
    for key in ("DEEPSEEK_API_KEY", "OPENAI_API_KEY", "MOONSHOT_API_KEY", "KIMI_API_KEY",
                "EMBEDDING_API_KEY", "RERANK_API_KEY"):
        monkeypatch.setenv(key, "")
    title = "Evaluation of Atlas Signals"
    source = tmp_path / "article.txt"
    source.write_text(f"Title: {title}\nAuthors: Dana Mills\nYear: 2022\n"
                      "Abstract: Atlas denotes both a corpus and a method in signal detection. "
                      "We compare results on two validation sets.\n1. Introduction\n", encoding="utf-8")
    sid = hashlib.sha256(source.read_bytes()).hexdigest()
    catalog = tmp_path / "data" / "catalog" / (sid + ".json")
    catalog.parent.mkdir(parents=True)
    catalog.write_text(json.dumps({
        "source_hash": sid, "title": title, "url": "https://example.org/article",
        "authors": ["Dana Mills"], "year": 2022, "headings": [
            {"type": "method", "name": "Atlas", "phrase": "Atlas"},
            {"type": "dataset", "name": "Atlas", "phrase": "Atlas"},
            {"type": "topic", "name": "Signal detection", "phrase": "signal detection"},
        ],
    }))
    config = load_config(tmp_path)
    assert ingest(config, source, quality_mode="basic")["status"] == "indexed"
    with TestClient(create_app(tmp_path)) as client:
        pages = {p["type"]: p for p in client.get("/api/wiki/pages").json()["items"]}
        assert set(pages) == {"paper", "method", "dataset", "topic"}
        yield client, pages, config, catalog


def backlinks(client, page, **params):
    response = client.get(f"/api/wiki/pages/{page['id']}/research-notes", params=params)
    assert response.status_code == 200, response.text
    value = response.json()
    assert value["stable_id"] == page["stable_id"]
    return value


def test_link_four_page_types_edit_paginate_and_remove(library):
    client, pages, _, _ = library
    keys = [p["stable_id"] for p in pages.values()]
    assert len(set(keys)) == 4
    for p in pages.values():
        assert client.get(f"/api/wiki/pages/{p['id']}").json()["stable_id"] == p["stable_id"]
        exact = client.get("/api/wiki/pages", params={"stable_id": p["stable_id"]}).json()
        assert exact["total"] == 1 and exact["items"][0]["id"] == p["id"]

    create = client.post(NOTES, json={"title": "My reading", "content": "Working draft",
                                     "wiki_page_keys": [*keys, keys[0]]})
    assert create.status_code == 201, create.text
    note = create.json()
    assert len(note["wiki_pages"]) == 4
    for link in note["wiki_pages"]:
        page = pages[link["type"]]
        assert link["available"] and link["id"] == page["id"] and link["stable_id"] == page["stable_id"]
        assert [n["id"] for n in backlinks(client, page)["items"]] == [note["id"]]

    note_url = f"{NOTES}/{note['id']}"
    text_update = client.patch(note_url, json={"content": "Edited draft"}).json()
    assert text_update["wiki_pages"] == note["wiki_pages"]
    dataset = pages["dataset"]
    changed = client.patch(note_url, json={"wiki_page_keys": [dataset["stable_id"]]}).json()
    assert changed["content"] == "Edited draft"
    assert [p["stable_id"] for p in changed["wiki_pages"]] == [dataset["stable_id"]]
    assert backlinks(client, pages["method"])["total"] == 0  # Same name, different page type.
    other = client.post(NOTES, json={"title": "Another reader", "content": "Second draft",
                                    "wiki_page_keys": [dataset["stable_id"]]}).json()
    first, second = [backlinks(client, dataset, limit=1, offset=n) for n in (0, 1)]
    assert first["total"] == second["total"] == 2
    assert {first["items"][0]["id"], second["items"][0]["id"]} == {note["id"], other["id"]}
    assert client.patch(note_url, json={"wiki_page_keys": []}).json()["wiki_pages"] == []
    assert client.delete(f"{NOTES}/{other['id']}").json()["deleted"]
    empty = backlinks(client, dataset)
    assert empty["items"] == [] and empty["total"] == 0


def test_stale_links_recover_only_for_same_identity_and_invalid_writes_are_atomic(library):
    client, pages, config, catalog = library
    saved = catalog.read_text()
    method, dataset = pages["method"], pages["dataset"]
    key = method["stable_id"]
    draft = {"title": "Read Atlas", "content": "Check conditions", "wiki_page_keys": [key]}
    note_id = client.post(NOTES, json=draft).json()["id"]
    note_url = f"{NOTES}/{note_id}"
    current = json.loads(saved)
    current["headings"] = [h for h in current["headings"] if h["type"] != "method"]
    catalog.write_text(json.dumps(current))
    assert CompilationService(config).run()["status"] == "succeeded"
    rebuild(config)

    stale, = client.get(note_url).json()["wiki_pages"]
    assert not stale["available"] and stale["id"] is None
    assert stale["type"] == "method" and stale["stable_id"] == key
    assert backlinks(client, dataset)["total"] == 0
    assert client.post(NOTES, json=draft).status_code == 422
    assert client.get(NOTES).json()["total"] == 1
    keep = client.patch(note_url, json={"wiki_page_keys": [key, dataset["stable_id"]]}).json()
    assert {p["stable_id"] for p in keep["wiki_pages"]} == {key, dataset["stable_id"]}
    bad_key = "paper:" + "f" * 64
    reject = client.patch(note_url, json={"title": "Should roll back", "wiki_page_keys": [bad_key]})
    assert reject.status_code == 422
    after = client.get(note_url).json()
    assert after["title"] == draft["title"] and after["wiki_pages"] == keep["wiki_pages"]

    catalog.write_text(saved)
    assert CompilationService(config).run()["status"] == "succeeded"
    rebuild(config)
    restored = next(x for x in client.get(note_url).json()["wiki_pages"] if x["type"] == "method")
    assert restored["available"] and restored["stable_id"] == key and restored["id"] != method["id"]
    assert [n["id"] for n in backlinks(client, restored)["items"]] == [note_id]


def test_associations_are_navigation_only_even_for_ai_notes(library):
    client, pages, config, _ = library
    question = "What does the Atlas paper report?"
    answer = client.post("/api/ask", json={"question": question}).json()
    citation = answer["sources"][0]
    span = citation["provenance"][0]
    private = "HYPOTHESIS_ONLY_843671"
    created = client.post(NOTES, json={"origin": "ai", "title": private, "question": question,
                                      "content": answer["answer"], "citations": [{
                                          "citation_index": citation["citation_index"], "provenance": [span]}]})
    assert created.status_code == 201, created.text
    note = created.json()
    assert note["wiki_pages"] == []  # A citation alone is never an explicit link.
    assert [n["id"] for n in backlinks(client, pages["paper"])["items"]] == [note["id"]]
    assert not backlinks(client, pages["topic"])["items"]
    assert client.patch(f"{NOTES}/{note['id']}", json={"wiki_page_keys": [pages["paper"]["stable_id"]]}).is_success
    assert backlinks(client, pages["paper"])["total"] == 1
    before = {p: p.read_bytes() for p in config.wiki_root.rglob("*.md")}
    linked = client.patch(f"{NOTES}/{note['id']}", json={"content": private,
                          "wiki_page_keys": [pages["topic"]["stable_id"]]}).json()
    assert linked["original_answer"] == answer["answer"] and linked["evidence_refs"] == note["evidence_refs"]
    assert linked["review_status"] == "personal_note_unreviewed"
    # The edited body no longer contains these words. Only the saved snapshot matches.
    unique_quote = span["evidence_text"][-25:].strip()
    assert client.get(NOTES, params={"q": unique_quote, "kind": "interpretation"}).json()["total"] == 1
    assert client.get(NOTES, params={"q": unique_quote, "kind": "hypothesis"}).json()["total"] == 0
    assert client.get(NOTES, params={"q": pages["topic"]["title"]}).json()["total"] == 1
    rebuild(config)
    assert all(p.read_bytes() == text for p, text in before.items())
    assert private not in str(client.get("/api/search", params={"q": private}).json()["items"])
    assert private not in str(client.get("/api/graph/research", params={"center": "__all__"}).json())
    evidence = client.post("/api/ask", json={"question": f"What is {private}?"}).json()["sources"]
    assert private not in str(evidence)


def test_existing_note_created_before_association_schema_is_retained(tmp_path):
    config = load_config(tmp_path)
    config.db_path.parent.mkdir(parents=True, exist_ok=True)
    ident = "9" * 32
    with sqlite3.connect(config.db_path) as conn:
        conn.execute("""CREATE TABLE research_notes (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, content TEXT NOT NULL, origin TEXT NOT NULL,
            question TEXT NOT NULL, original_answer TEXT NOT NULL, evidence_refs TEXT NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
        conn.execute("INSERT INTO research_notes VALUES (?,?,?,?,?,?,?,?,?)",
                     (ident, "Old note", "Retained text", "human", "", "", "[]", "2026-11-01", "2026-11-01"))
        conn.executescript("""
            CREATE TABLE wiki_pages (id INTEGER PRIMARY KEY, title TEXT, type TEXT, path TEXT UNIQUE,
                                     created_at TEXT, updated_at TEXT, content_hash TEXT);
            CREATE TABLE chunks (id INTEGER PRIMARY KEY, page_id INTEGER, content TEXT, source TEXT);
        """)
        key = "method:0123456789abcdef"
        path = str(config.wiki_root / "methods" / "Atlas.md")
        conn.execute("INSERT INTO wiki_pages(id,title,type,path) VALUES (1, 'Atlas', 'method', ?)", (path,))
        markdown = f"---\nid: {key}\ntype: method\ncanonical_id: {key}\n---\n\n# Atlas"
        conn.execute("INSERT INTO chunks(page_id,content,source) VALUES (1,?,?)", (markdown, path))
    with TestClient(create_app(tmp_path)) as client:
        note = client.get(f"{NOTES}/{ident}").json()
        assert note["wiki_pages"] == [] and note["content"] == "Retained text"
        old_page, = client.get("/api/wiki/pages", params={"stable_id": key}).json()["items"]
        assert old_page["stable_id"] == key and old_page["id"] == 1
        revised = client.patch(f"{NOTES}/{ident}", json={"title": "Revised old note", "wiki_page_keys": [key]})
        assert revised.json()["wiki_pages"][0]["stable_id"] == key


def test_selected_materials_are_opt_in_generation_context(library, monkeypatch):
    from researchwiki.web import app as web
    from researchwiki.qa.selected_materials import resolve_materials

    client, pages, config, _ = library
    page = pages["paper"]
    sid = page["stable_id"].split(":")[1]
    created = client.post(NOTES, json={"title": "Ideas", "content": "Tentative mechanism [987]",
                                      "note_kind": "hypothesis"}).json()
    picked = {"context_wiki_keys": [page["stable_id"]], "context_note_ids": [created["id"]]}
    calls = []

    def answer(config, question, **options):
        calls.append(options)
        return {"answer": "test", "sources": []}

    monkeypatch.setattr(web, "do_ask_with_metadata", answer)
    body = {"question": "What mechanism does this paper use?", "source_ids": [sid]}
    client.post("/api/ask", json=body).raise_for_status()
    assert "selected_background" not in calls[-1]
    client.post("/api/ask", json={**body, **picked}).raise_for_status()
    contents = json.loads(calls[-1]["selected_background"])
    assert calls[-1]["source_ids"] == [sid]
    assert [r["kind"] for r in contents] == ["wiki_overview", "personal_note/hypothesis"]
    assert "Tentative mechanism" in contents[1]["text"] and "[987]" not in contents[1]["text"]
    assert all("citation_index" not in r and "sources" not in r for r in contents)
    mixed = resolve_materials(config, [page["stable_id"]], [], [],
                              lambda _: {"stable_id": page["stable_id"], "title": "Example",
                                         "content": "Other paper text", "sources": [{"source_id": sid}]})
    assert json.loads(mixed)[0]["text"] == ""
    for endpoint in ("/api/ask", "/api/ask/stream"):
        assert client.post(endpoint, json={**body, **picked, "evidence_scope": "raw"}).status_code == 422
        assert client.post(endpoint, json={**body, "context_note_ids": ["f" * 32]}).status_code == 422
        assert client.post(endpoint, json={**body, "context_wiki_keys": ["../other.md"]}).status_code == 422


def test_personal_hypothesis_is_never_an_evidence_source(library):
    client, _, _, _ = library
    note = client.post(NOTES, json={"title": "Hypothesis", "content": "Unverified Atlas achieves 100%.",
                                   "note_kind": "hypothesis"}).json()
    req = {"question": "这篇论文的正确率是多少？", "source_ids": [], "answer_policy": "grounded",
           "context_note_ids": [note["id"]]}
    for endpoint in ("/api/ask", "/api/ask/stream"):
        response = client.post(endpoint, json=req)
        response.raise_for_status()
        result = response.json() if endpoint.endswith("ask") else json.loads(
            response.text.split("event: result\ndata: ")[-1].splitlines()[0])
        assert result["sources"] == [] and "100%" not in result["answer"]
