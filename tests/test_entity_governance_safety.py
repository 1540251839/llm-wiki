"""Identity transactions keep source facts, newer imports and historical links."""
import hashlib
import json
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import pytest

from researchwiki.app import initialize, rebuild
from researchwiki.compilation import CompilationService
from researchwiki.config import Config, DEFAULT_CONFIG
from researchwiki.extraction.metadata_refresh import _snapshot
from researchwiki.index.database import Database
from researchwiki.models import EntityMention, StructuredPaper
from researchwiki.verification.claims import ClaimsService
from researchwiki.wiki.entity_candidates import entity_inventory, pair_fingerprint
from researchwiki.wiki.governance import EntityGovernanceService, GovernanceConflict
from researchwiki.wiki.manager import NOTE_START


def add_source(config, title, method):
    usage = f"We use {method} for adversarial optimization in {title}."
    experiment = f"We evaluate {method} on AdvBench and report a score of 0.75."
    located_pending = f"The {method} configuration is detailed in this source."
    text = title + "\n\n" + "\n\n".join([usage, experiment, located_pending])
    sid = hashlib.sha256(text.encode()).hexdigest()
    raw = config.root / "raw" / "papers" / (sid + ".txt")
    raw.write_text(text, encoding="utf-8")
    paper = StructuredPaper(title=title, source_hash=sid, source_path=str(raw),
        abstract="A source-grounded adversarial optimization experiment with complete text evidence.",
        methods=[EntityMention(method)], datasets=[EntityMention("AdvBench")],
        claims=[
            {"statement": usage, "claim_type": "method_usage",
             "entities": [{"type": "method", "name": method}], "attributes": {"role": "optimization"}},
            {"statement": experiment, "claim_type": "experiment_result",
             "entities": [{"type": "method", "name": method}, {"type": "dataset", "name": "AdvBench"}],
             "attributes": {"metric": "score", "value": .75}},
            {"statement": f"{method} is robust in all configurations.", "claim_type": "finding",
             "entities": [{"type": "method", "name": method}], "evidence": {"quote": located_pending}},
            {"statement": f"{method} achieves 99.9% accuracy.", "claim_type": "finding",
             "entities": [{"type": "method", "name": method}]},
        ])
    cache = config.root / "data" / "extractions" / (sid + ".json")
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(paper.to_dict(), ensure_ascii=False), encoding="utf-8")
    db = Database(config.db_path)
    try:
        db.register_source(sid, str(raw), str(raw), "text/plain", raw.stat().st_size)
        db.upsert_paper(sid, title, [], None, str(raw), str(raw), "INDEXED")
    finally:
        db.close()
    return sid, raw, cache


@pytest.fixture
def library(tmp_path):
    config = Config(root=tmp_path, **deepcopy(DEFAULT_CONFIG))
    initialize(config)
    inputs = [add_source(config, title, method) for title, method in [
        ("Grounded Study Alpha", "GCG attack"), ("Grounded Study Beta", "GCG"),
        ("Grounded Study Gamma", "Greedy Coordinate Gradient")]]
    service = CompilationService(config)
    assert service.run()["status"] == "succeeded"
    # Human-reviewed status/reason/audit must also survive identity operations.
    sid = inputs[0][0]
    claims = ClaimsService(config)
    supported = next(item for item in claims.load(sid)["claims"]
                     if item["claim_type"] == "method_usage" and item["verification"]["status"] == "supported")
    claims.review(sid, supported["claim_id"], "contradicted", "The author statement is disputed in this local review.")
    assert service.run()["status"] == "succeeded"
    rebuild(config)
    (tmp_path / "data" / "private").mkdir(exist_ok=True)
    (tmp_path / "data" / "private" / "fixture-key.txt").write_text("fixture-only-not-a-real-key")
    (tmp_path / ".env").write_text("EXAMPLE_ONLY=fixture-value\n")
    return config, EntityGovernanceService(config), service, inputs


def methods(config):
    return {item["name"]: item for item in entity_inventory(config) if item["type"] == "method"}


def preview(service, first, second, target):
    values = methods(service.config)
    left, right = values[first], values[second]
    return service.preview(left["canonical_id"], right["canonical_id"], values[target]["canonical_id"],
                           service.policy()["revision"], pair_fingerprint(left, right))


def apply_merge(service, first, second, target):
    return service.commit(preview(service, first, second, target)["preview_token"], True)


def fact_contract(manifest):
    return {page["id"]: {"claims": page["claims"], "evidence": page["evidence"]}
            for page in manifest["pages"] if page["type"] == "paper"}


def rollback_files(config):
    roots = [config.wiki_root, config.root / "raw", config.root / "data" / "claims",
             config.root / "data" / "extractions", config.root / "data" / "compilation",
             config.root / "data" / "private"]
    result = _snapshot(roots)
    result[config.root / ".env"] = (config.root / ".env").read_bytes()
    policy = config.root / "data" / "entity_governance.json"
    if policy.exists():
        result[policy] = policy.read_bytes()
    return result


def database_dump(config):
    db = Database(config.db_path)
    try:
        return "\n".join(db.conn.iterdump())
    finally:
        db.close()


@pytest.mark.parametrize("first_target", ["GCG", "GCG attack"])
def test_multihop_merge_new_import_then_undo_preserves_facts_notes_and_old_ids(library, first_target):
    config, governance, compiler, inputs = library
    original = methods(config)
    immutable = {path: path.read_bytes() for _, raw, cache in inputs for path in (raw, cache)}
    original_claims = _snapshot([config.root / "data" / "claims"])
    original_facts = fact_contract(compiler.manifest())
    statuses = {item["verification"]["status"] for path in original_claims for item in json.loads(original_claims[path])["claims"]}
    assert {"supported", "pending_review", "insufficient", "contradicted"} <= statuses
    for name, value in original.items():
        path = config.root / value["path"]
        path.write_text(path.read_text().replace(NOTE_START, NOTE_START + "\nPERSONAL-" + name + "-NOTE\n"))
    first = apply_merge(governance, "GCG attack", "GCG", first_target)
    second = apply_merge(governance, first_target, "Greedy Coordinate Gradient", "Greedy Coordinate Gradient")
    assert fact_contract(compiler.manifest()) == original_facts
    assert _snapshot([config.root / "data" / "claims"]) == original_claims
    assert all(path.read_bytes() == before for path, before in immutable.items())
    final = methods(config)["Greedy Coordinate Gradient"]
    contents = (config.root / final["path"]).read_text()
    assert all(contents.count("PERSONAL-" + name + "-NOTE") == 1 for name in original)
    db = Database(config.db_path)
    try:
        assert all(governance.redirect_page_id(value["wiki_page_id"], db) == final["wiki_page_id"]
                   for value in original.values())
    finally:
        db.close()
    newest = add_source(config, "Grounded Study Delta", "GCG attack")
    assert compiler.run()["status"] == "succeeded"
    rebuild(config)
    current_facts = fact_contract(compiler.manifest())
    assert len(current_facts) == 4
    current_claims = _snapshot([config.root / "data" / "claims"])
    target_path = config.root / final["path"]
    target_path.write_text(target_path.read_text().replace(NOTE_START, NOTE_START + "\nANNOTATION-AFTER-IMPORT\n"))
    governance.undo(second["operation_id"], governance.policy()["revision"], True)
    assert set(methods(config)) == {first_target, "Greedy Coordinate Gradient"}
    governance.undo(first["operation_id"], governance.policy()["revision"], True)
    assert set(methods(config)) == set(original)
    assert fact_contract(compiler.manifest()) == current_facts
    assert _snapshot([config.root / "data" / "claims"]) == current_claims
    assert newest[1].is_file() and newest[2].is_file()
    assert "ANNOTATION-AFTER-IMPORT" in target_path.read_text()
    db = Database(config.db_path)
    try:
        for name, value in original.items():
            resolved = db.get_wiki_page(governance.redirect_page_id(value["wiki_page_id"], db))
            assert resolved is not None and resolved["title"] == name
        assert db.conn.execute("SELECT count(*) FROM papers WHERE status<>'DELETED'").fetchone()[0] == 4
    finally:
        db.close()


def test_late_graph_failure_restores_files_policy_and_entire_database(library):
    config, governance, _, _ = library
    proposal = preview(governance, "GCG", "GCG attack", "GCG")
    files_before, database_before = rollback_files(config), database_dump(config)
    assert not governance.path.exists()
    with patch("researchwiki.wiki.governance.extract_graph", side_effect=RuntimeError("INJECTED GRAPH FAILURE")):
        with pytest.raises(RuntimeError, match="INJECTED GRAPH FAILURE"):
            governance.commit(proposal["preview_token"], True)
    assert rollback_files(config) == files_before
    assert database_dump(config) == database_before
    assert not governance.path.exists()
    assert governance.policy()["revision"] == 0
    assert set(methods(config)) == {"GCG", "GCG attack", "Greedy Coordinate Gradient"}


def test_accidental_extraction_mutation_is_detected_and_fully_restored(library):
    config, governance, _, inputs = library
    proposal = preview(governance, "GCG", "GCG attack", "GCG")
    files_before, database_before = rollback_files(config), database_dump(config)
    run_original = CompilationService.run

    def unsafe_compile(service, *args, **kwargs):
        result = run_original(service, *args, **kwargs)
        payload = json.loads(inputs[0][2].read_text())
        payload["methodology"] = "INJECTED MUTATION MUST NOT SURVIVE ROLLBACK"
        inputs[0][2].write_text(json.dumps(payload))
        return result

    with patch("researchwiki.wiki.governance.CompilationService.run", unsafe_compile):
        with pytest.raises(GovernanceConflict, match="原始抽取发生变化"):
            governance.commit(proposal["preview_token"], True)
    assert rollback_files(config) == files_before
    assert database_dump(config) == database_before
    assert not governance.path.exists()


def test_preview_expires_when_uncompiled_extraction_input_changes(library):
    config, governance, _, inputs = library
    proposal = preview(governance, "GCG", "GCG attack", "GCG")
    payload = json.loads(inputs[0][2].read_text())
    payload["methodology"] = "A new uncompiled description must invalidate the reviewed snapshot."
    inputs[0][2].write_text(json.dumps(payload), encoding="utf-8")
    before = rollback_files(config)
    with pytest.raises(GovernanceConflict, match="发生变化"):
        governance.commit(proposal["preview_token"], True)
    assert rollback_files(config) == before
    assert not governance.path.exists()


@pytest.mark.parametrize("dimension", ["statement", "attributes", "entities", "verification", "evidence", "audit",
                                       "verification_reason", "verification_proposition", "verification_evidence_hash",
                                       "verification_reviewer", "verification_reviewed_at", "bundle_generation_revision"])
def test_claim_dimension_mutation_cannot_publish_and_is_rolled_back(library, dimension):
    config, governance, _, inputs = library
    proposal = preview(governance, "GCG", "GCG attack", "GCG")
    files_before, database_before = rollback_files(config), database_dump(config)
    run_original = CompilationService.run

    def unsafe_compile(service, *args, **kwargs):
        result = run_original(service, *args, **kwargs)
        path = config.root / "data" / "claims" / (inputs[0][0] + ".json")
        bundle = json.loads(path.read_text())
        claim = bundle["claims"][0]
        if dimension == "statement":
            claim["statement"] = "INJECTED different research statement"
        elif dimension == "attributes":
            claim["attributes"] = {"metric": "accuracy", "value": 99.9}
        elif dimension == "entities":
            claim["entities"] = [{"type": "method", "name": "INJECTED wrong entity"}]
        elif dimension == "verification":
            claim["verification"]["status"] = "INJECTED wrong status"
        elif dimension == "evidence":
            claim["evidence"]["char_start"] = 1234567
        elif dimension == "verification_reason":
            claim["verification"]["reason"] = "INJECTED unapproved review justification"
        elif dimension == "verification_proposition":
            claim["verification"]["proposition"] = not claim["verification"].get("proposition")
        elif dimension == "verification_evidence_hash":
            claim["verification"]["evidence_hash"] = "INJECTED different evidence binding"
        elif dimension == "verification_reviewer":
            claim["verification"]["reviewer"] = "INJECTED different reviewer"
        elif dimension == "verification_reviewed_at":
            claim["verification"]["reviewed_at"] = "INJECTED different review timestamp"
        elif dimension == "bundle_generation_revision":
            bundle["generation_revision"] = "INJECTED different extraction revision"
        else:
            bundle["audit"].append({"injected": "unapproved audit"})
        path.write_text(json.dumps(bundle))
        return result

    with patch("researchwiki.wiki.governance.CompilationService.run", unsafe_compile):
        with pytest.raises(GovernanceConflict, match="事实或审核状态变化"):
            governance.commit(proposal["preview_token"], True)
    assert rollback_files(config) == files_before
    assert database_dump(config) == database_before


def test_newly_queued_job_after_preview_blocks_commit_without_canceling_it(library):
    config, governance, _, inputs = library
    proposal = preview(governance, "GCG", "GCG attack", "GCG")
    db = Database(config.db_path)
    try:
        job = db.enqueue_ingest_job(inputs[0][0], str(inputs[0][1]), "high", 3)
    finally:
        db.close()
    files_before, database_before = rollback_files(config), database_dump(config)
    with pytest.raises(GovernanceConflict, match="未结束的导入任务"):
        governance.commit(proposal["preview_token"], True)
    assert rollback_files(config) == files_before
    assert database_dump(config) == database_before
    db = Database(config.db_path)
    try:
        assert db.get_ingest_job(job["id"])["status"] == "PENDING"
    finally:
        db.close()
