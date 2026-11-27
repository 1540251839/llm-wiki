"""One reviewed selection nominates only its live, source-backed Wiki knowledge."""
import pytest
from fastapi.testclient import TestClient

from researchwiki.app import initialize, rebuild
from researchwiki.compilation import CompilationService
from researchwiki.config import load_config
from researchwiki.verification import ClaimsService
from researchwiki.web import create_app
from researchwiki.wiki import synthesis
from researchwiki.wiki.manager import NOTE_START
from test_incremental_knowledge import add_paper, FACT, EXTENSION, VALUE


@pytest.fixture
def setup_library(tmp_path):
    cfg = load_config(tmp_path)
    initialize(cfg)
    paper, raw = add_paper(cfg, "Fusion example", [FACT, EXTENSION, VALUE.format(70)])
    service = CompilationService(cfg)
    assert service.run()["status"] == "succeeded"
    rebuild(cfg)
    page = next(p for p in service.manifest()["pages"] if p["type"] == "method")
    path = tmp_path / page["path"]
    path.write_text(path.read_text().replace(NOTE_START, NOTE_START + "\n手写记录"))
    key = page["id"]
    points = [op["point"] for op in service.knowledge_preview(key)["operations"]]
    facts = [next(p for p in points if p["statement"] == s) for s in (FACT, EXTENSION, VALUE.format(70))]
    cites = [{"citation_index": i, "provenance": [dict(r, evidence_text=r["quote"]) for r in p["evidence_refs"]]}
             for i, p in enumerate(facts, 1)]
    with TestClient(create_app(tmp_path)) as client:
        yield client, cfg, facts, key, cites, raw, path


def save(client, key, cites, *, kind="literature_fact"):
    payload = {"title": "选摘", "content": "研究结论 [2]", "origin": "ai", "research_mode": "deep",
               "note_kind": kind, "selected_only": True, "wiki_page_keys": [key], "citations": cites}
    response = client.post("/api/research-notes", json=payload)
    assert response.status_code == 201, response.text
    note = response.json()
    assert [r["citation_index"] for r in note["evidence_refs"]] == [2]
    return "/api/research-notes/" + note["id"]


def test_review_one_selected_point_and_keep_other_notes(setup_library):
    client, cfg, facts, key, cites, raw, path = setup_library
    service = CompilationService(cfg)
    token = service.knowledge_preview(key)["preview_token"]
    assert service.run(fusion=(key, token, facts[0]["knowledge_id"]))["status"] == "succeeded"
    rebuild(cfg)
    original = raw.read_bytes()
    before = synthesis.read_record(cfg.root, key)
    note = save(client, key, cites)
    for kind in ("interpretation", "hypothesis", "experiment_proposal"):
        other = save(client, key, cites, kind=kind)
        assert client.post(other + "/wiki-suggestions", json={"entity_id": key}).status_code == 409
    api = note + "/wiki-suggestions"
    proposals = client.post(api, json={"entity_id": key}).json()["items"]
    assert len(proposals) == 1 and proposals[0]["statement"] == EXTENSION
    assert proposals == client.post(api, json={"entity_id": key}).json()["items"]
    assert client.get(note).json()["wiki_suggestions"] == proposals
    endpoint = api + "/" + proposals[0]["id"] + "/confirm"
    assert client.post(endpoint, json={}).status_code == 400
    assert before == synthesis.read_record(cfg.root, key)
    assert client.post(endpoint, json={"confirm": True}).status_code == 200
    assert client.post(endpoint, json={"confirm": True}).status_code == 200
    after = synthesis.read_record(cfg.root, key)
    assert after["revision"] == before["revision"] + 1
    assert after["points"][0] == before["points"][0]
    assert {p["statement"] for p in after["points"]} == {FACT, EXTENSION}
    assert raw.read_bytes() == original and "手写记录" in path.read_text()
    assert "研究结论" not in path.read_text() and client.get(note).json()["wiki_suggestions"][0]["status"] == "accepted"
    assert not client.post(api, json={"entity_id": key}).json()["items"]


@pytest.mark.parametrize("change", ["note", "claim", "original"])
def test_changes_since_preview_block_confirmation(setup_library, change):
    client, cfg, facts, key, cites, raw, path = setup_library
    note = save(client, key, cites)
    api = note + "/wiki-suggestions"
    proposal = client.post(api, json={"entity_id": key}).json()["items"][0]
    if change == "note":
        client.patch(note, json={"content":"新的个人文字 [2]"}).raise_for_status()
    elif change == "claim":
        point = facts[1]
        ClaimsService(cfg).review(point["source_ids"][0], point["claim_ids"][0], "contradicted", "人工核对撤回")
    else:
        raw.write_text(raw.read_text() + "changed")
    assert client.post(api + "/" + proposal["id"] + "/confirm", json={"confirm": True}).status_code == 409
    assert synthesis.read_record(cfg.root, key)["revision"] == 0
    assert "手写记录" in path.read_text()


def test_broad_passage_does_not_nominate_unrelated_claims(setup_library):
    from researchwiki.parsing.pdf import parse_file

    client, cfg, facts, key, cites, raw, _ = setup_library
    ref = cites[1]["provenance"][0]
    page = parse_file(raw, backend=ref["parser_id"]).pages[ref["page_number"] - 1]
    wide = dict(ref, evidence_text=page.text, char_start=0, char_end=len(page.text))
    note = save(client, key, [{"citation_index": 2, "provenance": [wide]}])
    assert client.post(note + "/wiki-suggestions", json={"entity_id": key}).json()["items"] == []
