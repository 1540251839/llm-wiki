import hashlib
import json

import pytest

from researchwiki.app import initialize
from researchwiki.cli import main
from researchwiki.compilation import CompilationService
from researchwiki.config import load_config
from researchwiki.extraction.metadata_refresh import refresh_bibliography, _extraction_digest, _claim_invariants
from researchwiki.index.database import Database
from researchwiki.models import StructuredPaper
from researchwiki.parsing.pdf import parse_file
from researchwiki.verification.claims import ClaimsService, verify_paper, content_digest
from researchwiki.wiki.manager import WikiManager, NOTE_START


def _fixture(tmp_path, *, failed=False, human=False, text=None):
    config = load_config(tmp_path)
    initialize(config)
    text = text or ("Title: Reliable Bibliographic Study\nAuthors: Alice Smith, Bob Jones\nYear: 2024\n\n"
                    "Abstract: An experiment in evidence preservation.\n\n"
                    "The experiment achieves 90 percent accuracy.\n")
    source_id = hashlib.sha256(text.encode()).hexdigest()
    raw = tmp_path / "raw" / "papers" / (source_id + ".txt")
    raw.write_text(text)
    database = Database(config.db_path)
    database.register_source(source_id, str(raw), str(raw))
    database.upsert_paper(source_id, "Wrong Historical Title", ["Reference Author"], 1999,
                          str(raw), str(raw), "FAILED" if failed else "INDEXED", "Historical failure" if failed else "")
    database.close()
    cache = tmp_path / "data" / "extractions" / (source_id + ".json")
    if not failed:
        paper = StructuredPaper(title="Wrong Historical Title", authors=["Reference Author"], year=1999,
                                source_path=str(raw), source_hash=source_id,
                                extraction_mode="deep", abstract="An experiment in evidence preservation.",
                                research_problem="Evaluate evidence preservation.",
                                findings=["The experiment achieves 90 percent accuracy."],
                                claims=[{"statement": "The experiment achieves 90 percent accuracy.",
                                         "claim_type": "finding", "evidence": {
                                             "quote": "The experiment achieves 90 percent accuracy."}}],
                                extraction_meta={"generation_revision": "never-change", "elapsed_ms": 77,
                                                 "max_chunk_chars": 12000},
                                quality={"issues": [{"code": "unrelated_warning", "severity": "warning"},
                                                    {"code": "missing_metadata", "severity": "warning"}],
                                         "missing_metadata": ["authors", "year"]})
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(paper.to_dict(), ensure_ascii=False, indent=2))
        document = parse_file(raw)
        bundle = verify_paper(paper, document, source_id)
        if human:
            claim = bundle["claims"][0]
            claim["verification"]["method"] = "human_review"
            claim["verification"]["reason"] = "Human checked the original quotation."
            bundle["audit"] = [{"claim_id": claim["claim_id"], "reason": "human checked evidence"}]
        ClaimsService.write(tmp_path / "data" / "claims" / (source_id + ".json"), bundle)
        report = CompilationService(config).run()
        assert report["status"] == "succeeded", report
        database = Database(config.db_path)
        database.rebuild(WikiManager(config.wiki_root))
        database.close()
    return config, source_id, raw, cache


def _read_paper(config, source_id):
    database = Database(config.db_path)
    try:
        return database.get_paper(source_id)
    finally:
        database.close()


def _files(root):
    return {path.relative_to(root): path.read_bytes() for directory in (
        "wiki", "data/extractions", "data/claims", "data/compilation", "data/bibliography")
            for path in (root / directory).rglob("*") if path.is_file()}


def test_preview_is_read_only_and_reports_offline_provenance(tmp_path):
    config, source_id, raw, cache = _fixture(tmp_path)
    before = _files(tmp_path)
    old_record = _read_paper(config, source_id)
    preview = refresh_bibliography(config)
    assert preview["status"] == "preview"
    assert preview["model_requests"] == 0
    assert preview["changed_count"] == 1
    row = preview["items"][0]
    assert row["old"]["authors"] == ["Reference Author"]
    assert row["new"] == {"title": "Reliable Bibliographic Study", "authors": ["Alice Smith", "Bob Jones"], "year": 2024}
    assert row["provenance"]["authors"]["evidence"]
    assert _files(tmp_path) == before
    assert _read_paper(config, source_id) == old_record


def test_apply_updates_bibliography_and_index_without_reextracting(tmp_path, monkeypatch):
    config, source_id, raw, cache = _fixture(tmp_path)
    original = json.loads(cache.read_text())
    checkpoint = tmp_path / "data" / "ingest_checkpoints" / source_id / "extraction_saved.json"
    checkpoint.parent.mkdir(parents=True)
    checkpoint.write_bytes(b"checkpoint bytes must remain unchanged")
    raw_bytes = raw.read_bytes()
    from researchwiki.llm.client import LLMClient
    monkeypatch.setattr(LLMClient, "generate", lambda *_a, **_k: pytest.fail("metadata repair must not call models"))
    result = refresh_bibliography(config, apply=True)
    assert result["status"] == "applied"
    assert result["compilation"]["status"] == "succeeded"
    updated = json.loads(cache.read_text())
    assert updated["authors"] == ["Alice Smith", "Bob Jones"] and updated["year"] == 2024
    assert updated["title"] == "Reliable Bibliographic Study"
    for field in ("claims", "field_evidence", "extraction_mode", "source_hash", "findings", "research_problem"):
        assert updated[field] == original[field]
    assert updated["extraction_meta"]["generation_revision"] == "never-change"
    assert updated["quality"]["issues"][0] == original["quality"]["issues"][0]
    assert updated["quality"]["missing_metadata"] == ["keywords"]
    assert raw.read_bytes() == raw_bytes
    assert checkpoint.read_bytes() == b"checkpoint bytes must remain unchanged"
    record = _read_paper(config, source_id)
    assert record["status"] == "INDEXED" and record["authors"] == updated["authors"]
    database = Database(config.db_path)
    try:
        assert database.search("Reliable")[0]["title"] == "Reliable Bibliographic Study"
    finally:
        database.close()


def test_human_review_and_audit_survive_refresh_and_future_compile(tmp_path):
    config, source_id, raw, cache = _fixture(tmp_path, human=True)
    claim_path = tmp_path / "data" / "claims" / (source_id + ".json")
    before = json.loads(claim_path.read_text())
    refresh_bibliography(config, apply=True)
    after = json.loads(claim_path.read_text())
    assert _claim_invariants(after) == _claim_invariants(before)
    assert after["claims"][0]["verification"] == before["claims"][0]["verification"]
    assert after["audit"] == before["audit"]
    assert after["extraction_digest"] != before["extraction_digest"]
    assert after["extraction_digest"] == _extraction_digest(json.loads(cache.read_text()))
    assert CompilationService(config).run()["status"] == "succeeded"
    again = json.loads(claim_path.read_text())
    assert _claim_invariants(again) == _claim_invariants(before)
    assert again["claims"][0]["verification"] == before["claims"][0]["verification"]
    assert again["audit"] == before["audit"]


def test_human_corrected_statement_survives_header_migration(tmp_path):
    config, source_id, raw, cache = _fixture(tmp_path, human=True)
    claim_path = tmp_path / "data" / "claims" / (source_id + ".json")
    bundle = json.loads(claim_path.read_text())
    claim = bundle["claims"][0]
    claim["correction"] = {
        "original_statement_hash": content_digest(claim["statement"]),
        "statement": claim["statement"].rstrip("."), "quote": claim["evidence"]["quote"],
    }
    bundle = verify_paper(StructuredPaper.from_dict(json.loads(cache.read_text())), parse_file(raw),
                          source_id, existing=bundle)
    bundle["claims"][0]["verification"]["method"] = "human_review"
    bundle["claims"][0]["verification"]["reason"] = "Human corrected the exact original proposition."
    ClaimsService.write(claim_path, bundle)
    before = json.loads(claim_path.read_text())
    refresh_bibliography(config, apply=True)
    assert _claim_invariants(json.loads(claim_path.read_text())) == _claim_invariants(before)
    assert CompilationService(config).run()["status"] == "succeeded"
    assert _claim_invariants(json.loads(claim_path.read_text())) == _claim_invariants(before)


def test_second_repair_is_idempotent_and_skips_compilation(tmp_path, monkeypatch):
    config, source_id, raw, cache = _fixture(tmp_path)
    refresh_bibliography(config, apply=True)
    before = _files(tmp_path)
    monkeypatch.setattr(CompilationService, "run", lambda *_a, **_k: pytest.fail("unchanged repair should not recompile"))
    result = refresh_bibliography(config, apply=True)
    assert result["status"] == "unchanged" and result["changed_count"] == 0
    assert _files(tmp_path) == before


def test_missing_sidecar_only_does_not_republish_unchanged_extraction(tmp_path, monkeypatch):
    config, source_id, raw, cache = _fixture(tmp_path)
    refresh_bibliography(config, apply=True)
    sidecar = tmp_path / "data" / "bibliography" / (source_id + ".json")
    sidecar.unlink()
    cache_bytes = cache.read_bytes()
    record = _read_paper(config, source_id)
    monkeypatch.setattr(CompilationService, "run", lambda *_a, **_k: pytest.fail("sidecar is not compiled knowledge"))
    assert refresh_bibliography(config, apply=True)["status"] == "applied"
    assert sidecar.exists() and cache.read_bytes() == cache_bytes
    assert _read_paper(config, source_id) == record


def test_failed_without_extraction_remains_failed_and_has_no_new_wiki(tmp_path):
    config, source_id, raw, cache = _fixture(tmp_path, failed=True)
    old_record = _read_paper(config, source_id)
    result = refresh_bibliography(config, apply=True)
    record = _read_paper(config, source_id)
    assert result["status"] == "applied"
    assert record["authors"] == ["Alice Smith", "Bob Jones"] and record["year"] == 2024
    assert record["status"] == "FAILED" and record["error_message"] == old_record["error_message"]
    assert not cache.exists()
    assert not (config.wiki_root / "manifest.json").exists()
    assert not list(config.wiki_root.rglob("*.md"))
    sidecar = json.loads((tmp_path / "data" / "bibliography" / (source_id + ".json")).read_text())
    assert sidecar["source_id"] == sidecar["source_hash"] == source_id
    assert sidecar["authors"] == ["Alice Smith", "Bob Jones"] and sidecar["year"] == 2024


def test_failed_source_persists_first_submission_and_version_date_separately(tmp_path, monkeypatch):
    text = ("Title: Reliable Bibliographic Study\nAuthors: Patrick Chao, Alexander Robey\n"
            "arXiv:2310.08419v4 [cs.LG] 7 Jan 2024\n"
            "Originally submitted on 12 Oct 2023\nLast updated on 7 Jan 2024\n\n"
            "Abstract: An experiment with distinct initial and revised dates.\n")
    config, source_id, raw, cache = _fixture(tmp_path, failed=True, text=text)
    preview = refresh_bibliography(config)
    sidecar_path = tmp_path / "data" / "bibliography" / (source_id + ".json")
    assert not sidecar_path.exists()
    refresh_bibliography(config, apply=True)
    sidecar = json.loads(sidecar_path.read_text())
    assert sidecar["year"] == 2023
    assert sidecar["provenance"] == preview["items"][0]["provenance"]
    assert sidecar["provenance"]["year"]["date_history"][0]["year"] == 2024
    assert sidecar["authors"] == ["Patrick Chao", "Alexander Robey"]
    assert not cache.exists() and _read_paper(config, source_id)["status"] == "FAILED"
    before = sidecar_path.read_bytes()
    monkeypatch.setattr(CompilationService, "run", lambda *_a, **_k: pytest.fail("failed source should not compile"))
    again = refresh_bibliography(config, apply=True)
    assert again["status"] == "unchanged" and again["changed_count"] == 0
    assert sidecar_path.read_bytes() == before


def test_failed_sidecar_partial_write_is_rolled_back_even_in_empty_workspace(tmp_path, monkeypatch):
    config, source_id, raw, cache = _fixture(tmp_path, failed=True)
    before = _files(tmp_path)
    record = _read_paper(config, source_id)
    original_write = WikiManager._atomic_write

    def fail_after_sidecar_write(path, content):
        original_write(path, content)
        if path.parent.name == "bibliography":
            raise OSError("fixture sidecar failure")

    monkeypatch.setattr(WikiManager, "_atomic_write", staticmethod(fail_after_sidecar_write))
    with pytest.raises(OSError, match="fixture sidecar failure"):
        refresh_bibliography(config, apply=True)
    assert _files(tmp_path) == before
    assert _read_paper(config, source_id) == record
    assert not cache.exists()


def test_corrupted_or_other_source_sidecar_cannot_be_silently_overwritten(tmp_path):
    config, source_id, raw, cache = _fixture(tmp_path, failed=True)
    sidecar = tmp_path / "data" / "bibliography" / (source_id + ".json")
    sidecar.parent.mkdir()
    sidecar.write_text(json.dumps({"source_id": "another-source", "source_hash": source_id}))
    before = _files(tmp_path)
    with pytest.raises(ValueError, match="著录记录来源不符"):
        refresh_bibliography(config, apply=True)
    assert _files(tmp_path) == before


def test_existing_sidecar_is_restored_on_compilation_failure(tmp_path, monkeypatch):
    config, source_id, raw, cache = _fixture(tmp_path, human=True)
    sidecar = tmp_path / "data" / "bibliography" / (source_id + ".json")
    sidecar.parent.mkdir()
    sidecar.write_text(json.dumps({"source_id": source_id, "source_hash": source_id,
                                  "title": "Old sidecar", "authors": [], "year": 1999,
                                  "provenance": {"legacy": "keep original bytes on rollback"}}))
    before = _files(tmp_path)
    monkeypatch.setattr(CompilationService, "run", lambda *_a, **_k: {"status": "failed", "error": "fixture error"})
    with pytest.raises(RuntimeError, match="fixture error"):
        refresh_bibliography(config, apply=True)
    assert _files(tmp_path) == before


@pytest.mark.parametrize("status", ["PENDING", "RUNNING", "PAUSED"])
def test_apply_refuses_unfinished_jobs_without_mutating_metadata(tmp_path, status):
    config, source_id, raw, cache = _fixture(tmp_path)
    database = Database(config.db_path)
    job = database.enqueue_ingest_job(source_id, str(raw), quality_mode="high")
    database.conn.execute("UPDATE ingest_jobs SET status=? WHERE id=?", (status, job["id"]))
    database.conn.commit()
    database.close()
    before = _files(tmp_path)
    record = _read_paper(config, source_id)
    with pytest.raises(RuntimeError, match="未结束"):
        refresh_bibliography(config, apply=True)
    assert _files(tmp_path) == before
    assert _read_paper(config, source_id) == record


def test_hash_mismatch_refuses_preview_and_apply(tmp_path):
    config, source_id, raw, cache = _fixture(tmp_path)
    raw.write_text(raw.read_text() + "\nTampered text")
    old = cache.read_bytes()
    for apply in (False, True):
        with pytest.raises(ValueError, match="哈希不符"):
            refresh_bibliography(config, apply=apply)
    assert cache.read_bytes() == old


def test_invalid_claim_identity_does_not_inherit_review(tmp_path):
    config, source_id, raw, cache = _fixture(tmp_path, human=True)
    claim_path = tmp_path / "data" / "claims" / (source_id + ".json")
    value = json.loads(claim_path.read_text())
    value["extraction_digest"] = "unrelated-extraction"
    claim_path.write_text(json.dumps(value))
    before = _files(tmp_path)
    with pytest.raises(ValueError, match="禁止继承审核"):
        refresh_bibliography(config, apply=True)
    assert _files(tmp_path) == before


def test_compilation_failure_restores_cache_claims_wiki_and_database(tmp_path, monkeypatch):
    config, source_id, raw, cache = _fixture(tmp_path, human=True)
    before = _files(tmp_path)
    old_record = _read_paper(config, source_id)
    monkeypatch.setattr(CompilationService, "run", lambda *_a, **_k: {"status": "failed", "error": "fixture error"})
    with pytest.raises(RuntimeError, match="fixture error"):
        refresh_bibliography(config, apply=True)
    assert _files(tmp_path) == before
    assert _read_paper(config, source_id) == old_record


def test_index_failure_rolls_back_publication_and_all_database_metadata(tmp_path, monkeypatch):
    config, source_id, raw, cache = _fixture(tmp_path, human=True)
    before = _files(tmp_path)
    old_record = _read_paper(config, source_id)
    database = Database(config.db_path)
    old_index = [tuple(row) for row in database.conn.execute("SELECT * FROM wiki_pages ORDER BY id")]
    database.close()
    original_rebuild = Database.rebuild

    def fail_after_rebuild(database, *args, **kwargs):
        original_rebuild(database, *args, **kwargs)
        raise OSError("fixture index failure")

    monkeypatch.setattr(Database, "rebuild", fail_after_rebuild)
    with pytest.raises(OSError, match="fixture index failure"):
        refresh_bibliography(config, apply=True)
    assert _files(tmp_path) == before
    assert _read_paper(config, source_id) == old_record
    database = Database(config.db_path)
    try:
        assert [tuple(row) for row in database.conn.execute("SELECT * FROM wiki_pages ORDER BY id")] == old_index
    finally:
        database.close()


def test_actual_wiki_write_failure_restores_metadata_and_removes_failed_report(tmp_path, monkeypatch):
    config, source_id, raw, cache = _fixture(tmp_path, human=True)
    before = _files(tmp_path)
    record = _read_paper(config, source_id)
    original_write = WikiManager._atomic_write

    def fail_manifest(path, content):
        if path.name == "manifest.json":
            raise OSError("fixture manifest failure")
        original_write(path, content)

    monkeypatch.setattr(WikiManager, "_atomic_write", staticmethod(fail_manifest))
    with pytest.raises(RuntimeError, match="fixture manifest failure"):
        refresh_bibliography(config, apply=True)
    assert _files(tmp_path) == before
    assert _read_paper(config, source_id) == record


def test_corrected_title_keeps_stable_page_and_personal_notes(tmp_path):
    config, source_id, raw, cache = _fixture(tmp_path)
    manifest = json.loads((config.wiki_root / "manifest.json").read_text())
    page = config.root / next(item["path"] for item in manifest["pages"] if item["type"] == "paper")
    page.write_text(page.read_text().replace(NOTE_START + "\n", NOTE_START + "\nKeep my own notes untouched.\n"))
    refresh_bibliography(config, apply=True)
    after = json.loads((config.wiki_root / "manifest.json").read_text())
    assert next(item["path"] for item in after["pages"] if item["type"] == "paper") == page.relative_to(config.root).as_posix()
    assert "Keep my own notes untouched." in page.read_text()


def test_subset_does_not_change_unselected_document_metadata(tmp_path):
    config, source_id, raw, cache = _fixture(tmp_path)
    other_text = "Title: Another Bibliographic Study\nAuthors: Carol White\nYear: 2023\n"
    other_id = hashlib.sha256(other_text.encode()).hexdigest()
    other_raw = tmp_path / "raw" / "papers" / (other_id + ".txt")
    other_raw.write_text(other_text)
    database = Database(config.db_path)
    database.register_source(other_id, str(other_raw), str(other_raw))
    database.upsert_paper(other_id, "Unselected Title", [], None, str(other_raw), str(other_raw), "FAILED")
    database.close()
    before = _read_paper(config, other_id)
    refresh_bibliography(config, source_ids=[source_id], apply=True)
    assert _read_paper(config, other_id) == before


def test_unknown_or_deleted_selection_is_rejected(tmp_path):
    config, source_id, raw, cache = _fixture(tmp_path)
    with pytest.raises(ValueError, match="不存在或已删除"):
        refresh_bibliography(config, source_ids=["unknown"])
    database = Database(config.db_path)
    database.update_paper_status(source_id, "DELETED")
    database.close()
    assert refresh_bibliography(config)["source_count"] == 0
    with pytest.raises(ValueError, match="不存在或已删除"):
        refresh_bibliography(config, source_ids=[source_id])


def test_cli_previews_and_applies_only_selected_sources(tmp_path, capsys):
    config, first, _, _ = _fixture(tmp_path, human=True)
    _, second, _, _ = _fixture(tmp_path, text="Title: Second Paper Title\nAuthors: Carol White\nYear: 2022\n")
    _, protected, _, protected_cache = _fixture(tmp_path, text="Title: Disputed Byline\nAuthors: Dan Green\nYear: 2020\n")
    before = _files(tmp_path)
    protected_paper = _read_paper(config, protected)
    command = ["--root", str(tmp_path), "refresh-bibliography", first, second]

    main(command)
    preview = json.loads(capsys.readouterr().out)
    assert preview["status"] == "preview" and preview["model_requests"] == 0
    assert {row["source_id"] for row in preview["items"]} == {first, second}
    assert preview["changed_count"] == 2 and _files(tmp_path) == before
    main([*command, "--apply"])
    applied = json.loads(capsys.readouterr().out)
    assert applied["status"] == "applied" and applied["model_requests"] == 0
    assert applied["items"] == preview["items"]
    manifest = json.loads((config.wiki_root / "manifest.json").read_bytes())
    wiki = {page["id"]: page["title"] for page in manifest["pages"]}
    for row in applied["items"]:
        sid = row["source_id"]
        assert _read_paper(config, sid)["authors"] == row["new"]["authors"]
        assert wiki["paper:" + sid] == row["new"]["title"]
    assert _read_paper(config, protected) == protected_paper
    assert protected_cache.read_bytes() == before[protected_cache.relative_to(tmp_path)]
    main([*command, "--apply"])
    assert json.loads(capsys.readouterr().out)["status"] == "unchanged"


def test_cli_apply_requires_at_least_one_source(tmp_path):
    with pytest.raises(SystemExit) as error:
        main(["--root", str(tmp_path), "refresh-bibliography", "--apply"])
    assert error.value.code == 2
    assert not list(tmp_path.iterdir())
