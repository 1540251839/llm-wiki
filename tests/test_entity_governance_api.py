"""Offline entity-governance API acceptance against isolated, disposable data."""

import hashlib
import re
import json
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from researchwiki.app import initialize, rebuild
from researchwiki.compilation import CompilationService
from researchwiki.config import load_config
from researchwiki.index.database import Database
from researchwiki.models import EntityMention, StructuredPaper
from researchwiki.verification import ClaimsService
from researchwiki.web import create_app
from researchwiki.wiki.manager import NOTE_END, NOTE_START, WikiManager


NO_KEYS = {key: "" for key in ("DEEPSEEK_API_KEY", "OPENAI_API_KEY", "MOONSHOT_API_KEY", "KIMI_API_KEY")}


def add_source(config, title, method):
    fact = f"{method} is used to adapt the language model in {title}."
    extra = f"{method} is evaluated for Jailbreak Research in {title}."
    text = f"{title}\n\n{fact}\n\n{extra}\n"
    source_id = hashlib.sha256(text.encode()).hexdigest()
    raw = config.root / "raw" / "papers" / (source_id + ".txt")
    raw.write_text(text, encoding="utf-8")
    paper = StructuredPaper(
        title=title, authors=["Fixture Author"], year=2024,
        source_hash=source_id, source_path=str(raw),
        abstract="An isolated source-grounded research fixture.",
        methods=[EntityMention(method, description=f"A gradient attack called {method}.")],
        topics=["Jailbreak Research"],
        claims=[{"statement": statement, "claim_type": "method_usage",
                 "entities": [{"type": "method", "name": method}]}
                for statement in (fact, extra)],
    )
    cache = config.root / "data" / "extractions" / (source_id + ".json")
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(paper.to_dict(), ensure_ascii=False), encoding="utf-8")
    db = Database(config.db_path)
    try:
        db.register_source(source_id, str(raw), str(raw), "text/plain", raw.stat().st_size)
        db.upsert_paper(source_id, title, paper.authors, paper.year, str(raw), str(raw), "INDEXED")
    finally:
        db.close()
    return source_id


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    for key, value in NO_KEYS.items():
        monkeypatch.setenv(key, value)
    config = load_config(tmp_path)
    initialize(config)
    source_ids = [add_source(config, "Governance Study Alpha", "GCG"),
                  add_source(config, "Governance Study Beta", "GCG attack")]
    report = CompilationService(config).run()
    assert report["status"] == "succeeded", report
    claims = ClaimsService(config)
    pending = claims.load(source_ids[1])["claims"][0]
    claims.review(source_ids[1], pending["claim_id"], "pending_review", "Fixture requires semantic review")
    assert CompilationService(config).run()["status"] == "succeeded"
    rebuild(config)
    manifest = CompilationService(config).manifest()
    method_pages = {page["title"]: page for page in manifest["pages"] if page["type"] == "method"}
    assert set(method_pages) == {"GCG", "GCG attack"}
    for title, marker in (("GCG", "LeftPersonalNote999"), ("GCG attack", "RightPersonalNote888")):
        path = tmp_path / method_pages[title]["path"]
        content = path.read_text()
        assert NOTE_START in content and NOTE_END in content
        path.write_text(content.replace(NOTE_START + "\n\n", NOTE_START + "\n" + marker + "\n"), encoding="utf-8")
    # Index the user notes once. Governance must preserve them, not approve them.
    rebuild(config)
    with patch("researchwiki.web.app._drain_ingest_queue", return_value=None), \
            patch("researchwiki.llm.client.LLMClient.generate", side_effect=AssertionError("No model calls in governance tests")):
        with TestClient(create_app(tmp_path), raise_server_exceptions=False,
                        headers={"X-RW-Config-Action": "1"}) as client:
            assert client.get("/api/health").json()["llm"]["configured"] is False
            yield {"config": config, "root": tmp_path, "client": client,
                   "source_ids": source_ids, "method_pages": method_pages}


def get_state(workspace):
    response = workspace["client"].get("/api/entities/governance")
    assert response.status_code == 200, response.text
    value = response.json()
    assert {"revision", "candidates", "groups", "history"} <= set(value)
    return value


def get_pair(workspace):
    value = get_state(workspace)
    candidate = next(item for item in value["candidates"]["items"]
                     if {item["left"]["name"], item["right"]["name"]} == {"GCG", "GCG attack"})
    return value, candidate


def preview_merge(workspace, *, target_name="GCG"):
    value, pair = get_pair(workspace)
    target = next(item for item in (pair["left"], pair["right"]) if item["name"] == target_name)
    body = {"left_id": pair["left"]["canonical_id"], "right_id": pair["right"]["canonical_id"],
            "target_id": target["canonical_id"], "revision": value["revision"],
            "fingerprint": pair["fingerprint"], "reason": "Offline fixture confirms the same attack"}
    response = workspace["client"].post("/api/entities/preview", json=body)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["preview_token"] and preview["requires_review"] is True
    assert preview["target"]["canonical_id"] == target["canonical_id"]
    return preview


def commit(workspace, preview, *, confirm=True):
    return workspace["client"].post("/api/entities/merge", json={
        "preview_token": preview["preview_token"], "confirm": confirm,
        "reason": "Both names identify the same fixture attack",
    })


def protected_files(workspace):
    config = workspace["config"]
    paths = [path for directory in (config.root / "raw", config.root / "data" / "extractions",
                                    config.root / "data" / "claims")
             for path in directory.rglob("*") if path.is_file()]
    return {path.relative_to(config.root).as_posix(): path.read_bytes() for path in paths}


def wiki_snapshot(workspace):
    root = workspace["root"]
    paths = [path for path in (root / "wiki").rglob("*") if path.is_file()]
    policy = root / "data" / "entity_governance.json"
    if policy.is_file():
        paths.append(policy)
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in paths}


def indexed_snapshot(workspace):
    db = Database(workspace["config"].db_path)
    try:
        existing = {row[0] for row in db.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return {table: sorted(tuple(row) for row in db.conn.execute(f'SELECT * FROM "{table}"'))
                for table in ("wiki_pages", "aliases", "links", "page_sources", "page_evidence", "papers", "sources")
                if table in existing}
    finally:
        db.close()


def immutable_paper_pages(workspace):
    # Identity governance may redirect navigation links, never rewrite paper prose.
    return {page["path"]: re.sub(rb"\[\[method:[a-f0-9]{16}\|GCG(?: attack)?\]\]", b"[[GCG]]",
                                 (workspace["root"] / page["path"]).read_bytes())
            for page in CompilationService(workspace["config"]).manifest()["pages"] if page["type"] == "paper"}


def test_list_detail_and_preview_do_not_write_facts_or_wiki(workspace):
    files, wiki, indexed = protected_files(workspace), wiki_snapshot(workspace), indexed_snapshot(workspace)
    value, candidate = get_pair(workspace)
    assert candidate["score"] >= 0
    assert candidate["type"] == "method"
    assert candidate["reasons"]
    detail = workspace["client"].get("/api/entities/candidates/" + candidate["pair_id"])
    assert detail.status_code == 200, detail.text
    payload = detail.json()
    assert payload["revision"] == value["revision"]
    evidence = payload["left_evidence"] + payload["right_evidence"]
    assert evidence
    assert {item["kind"] for item in evidence} <= {"raw_excerpt", "supported"}
    assert all(item["source_hash_verified"] is True for item in evidence)
    for item in evidence:
        if item["char_end"] > item["char_start"]:
            raw = workspace["root"] / "raw" / "papers" / (item["source_id"] + ".txt")
            assert raw.read_text()[item["char_start"]:item["char_end"]] == item["text"]
    preview = preview_merge(workspace)
    assert preview["impact"]["pages_before"] > preview["impact"]["pages_after"]
    assert protected_files(workspace) == files
    assert wiki_snapshot(workspace) == wiki
    assert indexed_snapshot(workspace) == indexed
    # Read-only filtering follows the same stable canonical IDs.
    filtered = workspace["client"].get("/api/entities/governance?type=method&q=GCG&limit=100").json()
    assert filtered["candidates"]["items"]
    assert all(item["type"] == "method" for item in filtered["candidates"]["items"])


def test_merge_updates_search_graph_and_old_id_without_reapproving_claims(workspace):
    facts, papers = protected_files(workspace), immutable_paper_pages(workspace)
    old = workspace["method_pages"]["GCG attack"]
    client = workspace["client"]
    old_search = client.get("/api/wiki/pages?q=GCG%20attack&type=method").json()["items"]
    assert len(old_search) == 1
    old_page_id = old_search[0]["id"]
    preview = preview_merge(workspace)
    response = commit(workspace, preview)
    assert response.status_code == 200, response.text
    manifest = CompilationService(workspace["config"]).manifest()
    methods = [page for page in manifest["pages"] if page["type"] == "method"]
    assert len(methods) == 1 and methods[0]["title"] == "GCG"
    assert "GCG attack" in methods[0]["aliases"]
    assert protected_files(workspace) == facts
    assert immutable_paper_pages(workspace) == papers
    content = (workspace["root"] / methods[0]["path"]).read_text()
    assert "LeftPersonalNote999" in content and "RightPersonalNote888" in content
    assert (workspace["root"] / old["path"]).is_file()  # Recoverable history is not destroyed.
    search = client.get("/api/wiki/pages", params={"q": "GCG attack", "type": "method"}).json()
    assert search["total"] == 1 and search["items"][0]["title"] == "GCG"
    redirected = client.get(f"/api/wiki/pages/{old_page_id}")
    assert redirected.status_code == 200, redirected.text
    assert redirected.json()["title"] == "GCG"
    assert redirected.json()["id"] == search["items"][0]["id"]
    graph = client.get("/api/graph/research?center=__all__").json()
    graph_methods = [node for node in graph["nodes"] if node["type"] == "METHOD"]
    assert len(graph_methods) == 1 and "GCG attack" in graph_methods[0]["aliases"]
    assert graph["node_types"]["PAPER"] == 2
    assert not any("PersonalNote" in str(edge) for edge in graph["edges"])


def test_merge_can_keep_right_identity_and_is_stable_on_recompile(workspace):
    preview = preview_merge(workspace, target_name="GCG attack")
    response = commit(workspace, preview)
    assert response.status_code == 200, response.text
    methods = [page for page in CompilationService(workspace["config"]).manifest()["pages"] if page["type"] == "method"]
    assert methods[0]["title"] == "GCG attack"
    assert methods[0]["id"] == preview["target"]["canonical_id"]
    assert "GCG" in methods[0]["aliases"]
    assert CompilationService(workspace["config"]).run()["status"] == "succeeded"
    assert get_state(workspace)["candidates"]["total"] == 0


def test_reject_persists_decision_and_undo_restores_candidate(workspace):
    wiki, facts = wiki_snapshot(workspace), protected_files(workspace)
    value, pair = get_pair(workspace)
    response = workspace["client"].post("/api/entities/reject", json={
        "pair_id": pair["pair_id"], "revision": value["revision"], "fingerprint": pair["fingerprint"],
        "reason": "Similar names but distinct fixture versions",
    })
    assert response.status_code == 200, response.text
    after = get_state(workspace)
    assert not any(item["pair_id"] == pair["pair_id"] for item in after["candidates"]["items"])
    operation = next(item for item in after["history"] if item["action"] == "reject")
    assert operation["can_undo"] is True
    # A decision changes policy but never rewrites any Wiki page or source facts.
    assert {key: data for key, data in wiki_snapshot(workspace).items() if key.startswith("wiki/")} == {
        key: data for key, data in wiki.items() if key.startswith("wiki/")}
    assert protected_files(workspace) == facts
    restored = workspace["client"].post("/api/entities/undo", json={
        "operation_id": operation["id"], "revision": after["revision"], "confirm": True,
    })
    assert restored.status_code == 200, restored.text
    assert get_pair(workspace)[1]["pair_id"] == pair["pair_id"]


def test_merge_undo_restores_pages_aliases_and_notes(workspace):
    files, wiki, papers = protected_files(workspace), wiki_snapshot(workspace), immutable_paper_pages(workspace)
    response = commit(workspace, preview_merge(workspace))
    assert response.status_code == 200, response.text
    value = get_state(workspace)
    operation = next(item for item in value["history"] if item["action"] == "merge")
    assert operation["can_undo"] is True
    result = workspace["client"].post("/api/entities/undo", json={
        "operation_id": operation["id"], "revision": value["revision"], "confirm": True,
    })
    assert result.status_code == 200, result.text
    assert protected_files(workspace) == files
    assert immutable_paper_pages(workspace) == papers
    manifest = CompilationService(workspace["config"]).manifest()
    assert len([page for page in manifest["pages"] if page["type"] == "method"]) == 2
    for name in ("GCG", "GCG attack"):
        path = workspace["method_pages"][name]["path"]
        original_notes = WikiManager(workspace["config"].wiki_root)._user_notes(wiki[path].decode())
        restored_notes = WikiManager(workspace["config"].wiki_root)._user_notes((workspace["root"] / path).read_text())
        original_body = original_notes.replace(NOTE_START, "").replace(NOTE_END, "").strip()
        assert original_body in restored_notes
    assert get_pair(workspace)[1]


def test_alias_preview_and_commit_are_persistent_and_searchable(workspace):
    value, pair = get_pair(workspace)
    target = next(entity for entity in (pair["left"], pair["right"]) if entity["name"] == "GCG")
    facts = protected_files(workspace)
    alias = "Greedy Coordinate Gradient fixture alias"
    response = workspace["client"].post("/api/entities/aliases/preview", json={
        "canonical_id": target["canonical_id"], "alias": alias, "revision": value["revision"],
    })
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["preview_token"]
    assert protected_files(workspace) == facts
    response = commit(workspace, preview)
    assert response.status_code == 200, response.text
    results = workspace["client"].get("/api/wiki/pages", params={"q": alias, "type": "method"}).json()
    assert results["total"] == 1 and results["items"][0]["title"] == "GCG"
    group = next(item for item in get_state(workspace)["groups"] if item["canonical_id"] == target["canonical_id"])
    assert alias in group["aliases"]
    assert protected_files(workspace) == facts


def test_alias_collision_and_cross_type_merge_fail_without_changes(workspace):
    value, pair = get_pair(workspace)
    wiki = wiki_snapshot(workspace)
    collision = workspace["client"].post("/api/entities/aliases/preview", json={
        "canonical_id": pair["left"]["canonical_id"], "alias": pair["right"]["name"], "revision": value["revision"],
    })
    assert collision.status_code in (400, 409), collision.text
    topic = next(item for item in value["groups"] if item["type"] == "topic")
    cross_type = workspace["client"].post("/api/entities/preview", json={
        "left_id": pair["left"]["canonical_id"], "right_id": topic["canonical_id"],
        "target_id": pair["left"]["canonical_id"], "revision": value["revision"], "fingerprint": pair["fingerprint"],
    })
    assert cross_type.status_code in (400, 409), cross_type.text
    assert wiki_snapshot(workspace) == wiki


def test_duplicate_token_and_missing_confirmation_cannot_commit(workspace):
    preview = preview_merge(workspace)
    wiki = wiki_snapshot(workspace)
    result = commit(workspace, preview, confirm=False)
    assert result.status_code in (400, 422), result.text
    assert wiki_snapshot(workspace) == wiki
    first = commit(workspace, preview)
    assert first.status_code == 200, first.text
    after = wiki_snapshot(workspace)
    duplicate = commit(workspace, preview)
    assert duplicate.status_code == 409, duplicate.text
    assert wiki_snapshot(workspace) == after


def test_stale_revision_fingerprint_and_preview_token_are_rejected(workspace):
    value, pair = get_pair(workspace)
    target_id = pair["left"]["canonical_id"]
    invalid = workspace["client"].post("/api/entities/preview", json={
        "left_id": target_id, "right_id": pair["right"]["canonical_id"], "target_id": target_id,
        "revision": value["revision"], "fingerprint": "definitely-stale",
    })
    assert invalid.status_code == 409, invalid.text
    old_preview = preview_merge(workspace)
    alias = workspace["client"].post("/api/entities/aliases/preview", json={
        "canonical_id": target_id, "alias": "Reviewed Fixture Alias", "revision": value["revision"],
    })
    assert alias.status_code == 200, alias.text
    assert commit(workspace, alias.json()).status_code == 200
    after = wiki_snapshot(workspace)
    stale = commit(workspace, old_preview)
    assert stale.status_code == 409, stale.text
    assert wiki_snapshot(workspace) == after
    rejected = workspace["client"].post("/api/entities/reject", json={
        "pair_id": pair["pair_id"], "revision": value["revision"], "fingerprint": pair["fingerprint"],
    })
    assert rejected.status_code == 409, rejected.text


def test_active_ingest_blocks_merge_without_interrupting_job(workspace):
    preview = preview_merge(workspace)
    before = wiki_snapshot(workspace)
    config = workspace["config"]
    source_id = workspace["source_ids"][0]
    db = Database(config.db_path)
    try:
        raw = config.root / "raw" / "papers" / (source_id + ".txt")
        job = db.enqueue_ingest_job(source_id, str(raw), "standard", operation="enrich")
        db.update_ingest_job(job["id"], status="RUNNING")
    finally:
        db.close()
    response = commit(workspace, preview)
    assert response.status_code == 409, response.text
    assert wiki_snapshot(workspace) == before
    db = Database(config.db_path)
    try:
        assert db.get_ingest_job(job["id"])["status"] == "RUNNING"
        db.update_ingest_job(job["id"], status="FAILED", error_message="Fixture cleanup, no paid job")
    finally:
        db.close()


def test_compile_failure_rolls_back_policy_wiki_and_index(workspace):
    preview = preview_merge(workspace)
    wiki, files, indexed = wiki_snapshot(workspace), protected_files(workspace), indexed_snapshot(workspace)
    with patch.object(CompilationService, "run", side_effect=RuntimeError("Fixture injected compilation failure")):
        response = commit(workspace, preview)
    assert response.status_code >= 400, response.text
    assert wiki_snapshot(workspace) == wiki
    assert protected_files(workspace) == files
    assert indexed_snapshot(workspace) == indexed
    assert get_pair(workspace)[1]


def test_user_edit_after_merge_is_preserved_by_safe_projection_undo(workspace):
    assert commit(workspace, preview_merge(workspace)).status_code == 200
    value = get_state(workspace)
    operation = next(item for item in value["history"] if item["action"] == "merge")
    page = next(page for page in CompilationService(workspace["config"]).manifest()["pages"] if page["type"] == "method")
    path = workspace["root"] / page["path"]
    path.write_text(path.read_text().replace(NOTE_END, "UserEditedAfterMerge777\n" + NOTE_END), encoding="utf-8")
    before_notes = WikiManager(workspace["config"].wiki_root)._user_notes(path.read_text())
    result = workspace["client"].post("/api/entities/undo", json={
        "operation_id": operation["id"], "revision": value["revision"], "confirm": True,
    })
    # Undo reverses identity policy rather than restoring an old corpus snapshot.
    # Rejecting a stale request is safe; replaying the current notes is also safe.
    assert result.status_code in (200, 409), result.text
    after_notes = WikiManager(workspace["config"].wiki_root)._user_notes(path.read_text())
    assert before_notes.strip() in after_notes.strip()
    assert "UserEditedAfterMerge777" in after_notes


@pytest.mark.parametrize("headers", [
    {"X-RW-Config-Action": ""},
    {"Origin": "https://untrusted.example"},
    {"Sec-Fetch-Site": "cross-site"},
])
def test_entity_mutations_require_explicit_local_same_origin_write(workspace, headers):
    preview = preview_merge(workspace)
    before, facts, indexed = wiki_snapshot(workspace), protected_files(workspace), indexed_snapshot(workspace)
    response = workspace["client"].post("/api/entities/merge", headers=headers, json={
        "preview_token": preview["preview_token"], "confirm": True,
    })
    assert response.status_code == 403, response.text
    assert wiki_snapshot(workspace) == before
    assert protected_files(workspace) == facts
    assert indexed_snapshot(workspace) == indexed


def test_compilation_merges_similar_names_from_different_papers_and_remembers_a_split(tmp_path, monkeypatch):
    for key in NO_KEYS:
        monkeypatch.setenv(key, "")
    config = load_config(tmp_path)
    initialize(config)
    short = "Bilateral Multimodal Fusion"
    expanded = short + " (BMF)"
    ids = [add_source(config, "Fusion Study Alpha", short),
           add_source(config, "Fusion Study Beta", expanded),
           add_source(config, "Fusion Study Gamma", short + " v2")]
    compiler = CompilationService(config)
    # Reproduce an existing library produced by the previous compiler.
    with patch("researchwiki.compilation.project_automatic_merges", return_value=([], [])):
        assert compiler.run()["status"] == "succeeded"
        rebuild(config)
    old = next(p for p in compiler.manifest()["pages"] if p["title"] == expanded)
    old_path = tmp_path / old["path"]
    old_path.write_text(old_path.read_text().replace(NOTE_START, NOTE_START + "\nFusion annotation"))
    claims = {sid: (tmp_path / "data/claims" / (sid + ".json")).read_bytes() for sid in ids}
    preview = compiler.inventory()
    assert len(preview["auto_merges"]) == 1
    assert len([p for p in compiler.manifest()["pages"] if p["type"] == "method"]) == 3
    applied = compiler.run()
    assert applied["status"] == "succeeded"
    merge, = applied["auto_merges"]
    assert merge["from_id"] == old["id"] and merge["from_page_id"]
    stats = rebuild(config)
    assert stats.get("compiled_pages_paused", 0) == 0
    pages = [p for p in compiler.manifest()["pages"] if p["type"] == "method"]
    assert {p["title"] for p in pages} == {short, short + " v2"}
    canonical = next(p for p in pages if p["title"] == short)
    assert set(canonical["sources"]) == set(ids[:2])
    assert (tmp_path / canonical["path"]).read_text().count("Fusion annotation") == 1
    assert compiler.run()["input_digest"] == applied["input_digest"]
    from researchwiki.wiki.governance import EntityGovernanceService
    service = EntityGovernanceService(config)
    assert service.separate_automatic(merge["from_id"], merge["to_id"], 0)["status"] == "applied"
    assert not compiler.run()["auto_merges"]
    names = {p["title"] for p in compiler.manifest()["pages"] if p["type"] == "method"}
    assert names == {short, expanded, short + " v2"}
    db = Database(config.db_path)
    try:
        restored_id = service.redirect_page_id(merge["from_page_id"], db)
        assert db.get_wiki_page(restored_id)["stable_id"] == merge["from_id"]
    finally:
        db.close()
    action = service.policy()["history"][-1]
    service.undo(action["id"], 1, True)
    assert compiler.inventory()["auto_merges"]
    assert all((tmp_path / "data/claims" / (sid + ".json")).read_bytes() == raw for sid, raw in claims.items())
