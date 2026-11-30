"""The research-note loop persists editable drafts without promoting them to facts."""
from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi.testclient import TestClient

from researchwiki.app import ingest, delete_source
from researchwiki.config import load_config
from researchwiki.web.app import create_app


def _library(tmp_path):
    config = load_config(tmp_path)
    path = tmp_path / "paper.md"
    path.write_text(
        "# Research on DatasetExample\n\n## Method\n\n"
        "The method uses DatasetExample for testing and reports the observation.\n",
        encoding="utf-8",
    )
    source_id = hashlib.sha256(path.read_bytes()).hexdigest()
    assert ingest(config, path, quality_mode="basic")["status"] == "indexed"
    return config, source_id, path


def _citations(response):
    return [
        {"citation_index": source["citation_index"], "provenance": [
            {key: ref.get(key) for key in (
                "source_id", "page_number", "char_start", "char_end",
                "parser_id", "parser_version", "evidence_text"
            )} for ref in source["provenance"]
        ]} for source in response["sources"]
    ]


def test_capture_edit_restart_and_search_isolation(tmp_path):
    config, sid, original = _library(tmp_path)
    before = original.read_bytes()
    with TestClient(create_app(tmp_path)) as client:
        client.app.state.config.llm["api_key"] = ""
        qa = client.post("/api/ask", json={
            "question": "What does DatasetExample test?", "source_ids": [sid]
        }).json()
        assert qa["mode"] == "local_evidence" and qa["sources"]
        payload = {
            "origin": "ai", "title": "DatasetExample comparison",
            "question": qa["question"], "content": qa["answer"],
            "citations": _citations(qa)
        }
        created = client.post("/api/research-notes", json=payload)
        assert created.status_code == 201, created.text
        note = created.json()
        note_id = note["id"]
        assert note["origin"] == "ai" and note["original_answer"] == qa["answer"]
        assert note["review_status"] == "personal_note_unreviewed"
        assert note["source_ids"] == [sid] and note["evidence_refs"]
        assert all(ref["source_id"] == sid and ref["evidence_text"] for ref in note["evidence_refs"])
        assert client.get("/api/research-notes").json()["total"] == 1
        assert client.get("/api/research-notes/" + note_id).json()["evidence_refs"][0]["source_available"]
        update = client.patch("/api/research-notes/" + note_id, json={
            "title": "Revised note", "content": "SAVED_PERSONAL_NOTE_ONLY [1]"})
        assert update.status_code == 200, update.text
        revised = update.json()
        assert revised["edited"] and revised["original_answer"] == qa["answer"]
        assert revised["source_ids"] == [sid] and revised["title"] == "Revised note"
        # Editing a research note never changes Wiki content, source text or graph.
        assert original.read_bytes() == before
        search = client.get("/api/search", params={"q": "SAVED_PERSONAL_NOTE_ONLY"}).json()
        assert all("SAVED_PERSONAL_NOTE_ONLY" not in str(item) for item in search["items"])
        graph = client.get("/api/graph/research", params={"center": "__all__"}).json()
        assert "SAVED_PERSONAL_NOTE_ONLY" not in str(graph)
    # A note survives the browser's 25-answer history and app restarts.
    with TestClient(create_app(tmp_path)) as restarted:
        saved = restarted.get("/api/research-notes/" + note_id)
        assert saved.status_code == 200 and saved.json()["content"] == "SAVED_PERSONAL_NOTE_ONLY [1]"
        assert restarted.get("/api/research-notes").json()["items"][0]["id"] == note_id
        assert restarted.delete("/api/research-notes/" + note_id).json()["deleted"]
        assert restarted.get("/api/research-notes/" + note_id).status_code == 404


def test_invalid_provenance_never_becomes_a_note_source(tmp_path):
    config, sid, source = _library(tmp_path)
    with TestClient(create_app(tmp_path)) as client:
        client.app.state.config.llm["api_key"] = ""
        answer = client.post("/api/ask", json={"question": "DatasetExample testing", "source_ids": [sid]}).json()
        assert answer["sources"]
        payload = {"origin": "ai", "title": "Evidence test", "question": answer["question"],
                   "content": answer["answer"], "citations": _citations(answer)}
        tampered = [dict(row) for row in payload["citations"]]
        tampered[0] = {**tampered[0], "provenance": [
            {**tampered[0]["provenance"][0], "evidence_text": "invented unsupported quote"}
        ]}
        invalid = client.post("/api/research-notes", json={**payload, "citations": tampered})
        assert invalid.status_code == 422 and client.get("/api/research-notes").json()["total"] == 0
        assert client.post("/api/research-notes", json={
            "origin": "human", "title": "Bad", "content": "text", "citations": tampered
        }).status_code == 422
        okay = client.post("/api/research-notes", json=payload)
        assert okay.status_code == 201
        note_id = okay.json()["id"]
        assert client.patch("/api/research-notes/" + note_id, json={}).status_code == 422
        assert client.delete("/api/research-notes/not-an-id").status_code == 404
        assert client.post("/api/research-notes", json={
            "origin": "human", "title": "Own note", "content": "Human thoughts remain private."
        }).status_code == 201
    delete_source(config, sid)
    with TestClient(create_app(tmp_path)) as client:
        still = client.get("/api/research-notes/" + note_id)
        assert still.status_code == 200
        assert still.json()["evidence_refs"][0]["source_available"] is False
        assert client.get("/api/research-notes").json()["total"] == 2


def test_note_workspace_search_kind_and_pagination(tmp_path):
    _library(tmp_path)
    with TestClient(create_app(tmp_path)) as client:
        entries = [("First", "UniqueToken and 50% text", "hypothesis"),
                   ("Second", "uniquetoken", "interpretation"),
                   ("Third", "Other text", "hypothesis")]
        for title, body, kind in entries:
            assert client.post("/api/research-notes", json={"title": title, "content": body, "note_kind": kind}).status_code == 201
        response = client.get("/api/research-notes", params={"q": "UNIQUETOKEN", "kind": "hypothesis"}).json()
        assert response["total"] == 1 and response["items"][0]["title"] == "First"
        assert client.get("/api/research-notes", params={"q": "%"}).json()["total"] == 1
        assert client.get("/api/research-notes", params={"q": "' OR 1=1 --"}).json()["total"] == 0
        first = client.get("/api/research-notes", params={"limit": 1, "kind": "hypothesis"}).json()
        second = client.get("/api/research-notes", params={"limit": 1, "offset": 1, "kind": "hypothesis"}).json()
        assert first["total"] == second["total"] == 2 and first["items"][0]["id"] != second["items"][0]["id"]
        assert client.get("/api/research-notes", params={"kind": "invalid"}).status_code == 422
