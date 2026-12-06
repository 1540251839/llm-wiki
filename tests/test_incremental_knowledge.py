"""The review controls and compiler use the same source-checked knowledge record."""
from unittest.mock import patch
import json

from fastapi.testclient import TestClient

from researchwiki.app import initialize, rebuild
from researchwiki.compilation import CompilationService
from researchwiki.config import load_config
from researchwiki.index.database import Database
from researchwiki.models import EntityMention
from researchwiki.qa.retrieval import factual_text
from researchwiki.web import create_app
from researchwiki.wiki import synthesis
from researchwiki.wiki.manager import NOTE_START, WikiManager
from test_compilation_claims_v03 import source


FACT = "Evidence Fusion combines independently estimated belief masses."
EXTENSION = FACT[:-1] + " when training on expert annotations."
VALUE = "Evidence Fusion achieves accuracy of {} percent on Legal Corpus."
KINDS = {"method": "Evidence Fusion", "dataset": "Legal Corpus", "topic": "Mass assignment"}


def add_paper(config, title, statements):
    return source(config, title + "\n\n" + "\n\n".join(statements), title=title,
                  methods=[EntityMention(KINDS["method"])], datasets=[EntityMention(KINDS["dataset"])],
                  topics=[KINDS["topic"]],
                  claims=[{"statement": s, "evidence": {"quote": s}, "claim_type": "method",
                           "entities": [{"type": k, "name": v} for k,v in KINDS.items() if v in s]}
                          for s in statements])


def test_incremental_review_stable_ids_and_withdrawn_attribution(tmp_path):
    config = load_config(tmp_path)
    initialize(config)
    first, _ = add_paper(config, "Mass Assignment Study", [FACT, VALUE.format(70)])
    service = CompilationService(config)
    assert service.run()["status"] == "succeeded"
    page = next(p for p in service.manifest()["pages"] if p["type"] == "method")
    key = page["id"]
    path = tmp_path / page["path"]
    path.write_text(path.read_text().replace(NOTE_START, NOTE_START+"\nPrivate handwritten note"))
    before = path.read_bytes()
    plan = service.knowledge_preview(key)
    assert set(op["operation"] for op in plan["operations"]) == {"ADD"}
    assert path.read_bytes() == before and not synthesis.record_path(tmp_path,key).exists()
    confirmed = service.run(fusion=(key,plan["preview_token"]))
    assert confirmed["status"] == "succeeded"
    assert service.inventory()["input_digest"] == service.manifest()["input_digest"]
    record = synthesis.read_record(tmp_path,key)
    fact_id = next(p["knowledge_id"] for p in record["points"] if p["statement"] == FACT)
    assert record["revision"] == 1
    assert service.run(fusion=(key,plan["preview_token"]))["status"] == "succeeded"
    assert synthesis.read_record(tmp_path,key)["revision"] == 1
    second, _ = add_paper(config, "Follow-up Study", [FACT, EXTENSION, VALUE.format(65)])
    assert service.run()["status"] == "succeeded"
    assert "Private handwritten note" in path.read_text()
    plan2 = service.knowledge_preview(key)
    ops = {op["point"]["statement"]: op for op in plan2["operations"]}
    assert ops[FACT]["operation"] == "MERGE" and ops[FACT]["point"]["knowledge_id"] == fact_id
    assert ops[EXTENSION]["operation"] == "EXTEND"
    assert ops[VALUE.format(65)]["operation"] == "CONFLICT" and ops[VALUE.format(65)]["related_ids"]
    assert ops[VALUE.format(70)]["operation"] == "UNCHANGED"
    assert service.run(fusion=(key,plan["preview_token"]))["status"] == "failed"
    assert service.run(fusion=(key, plan2["preview_token"]))["status"] == "succeeded"
    record = synthesis.read_record(tmp_path,key)
    merged = next(p for p in record["points"] if p["knowledge_id"] == fact_id)
    assert set(merged["source_ids"]) == {first.source_hash, second.source_hash}
    assert len(merged["evidence_refs"]) == 2 and record["history"][-1]["sources"]["added"] == [second.source_hash]
    body = path.read_text()
    assert body.count(FACT) == 1 and "待辨析的跨论文差异" in body
    assert "知识变更记录" not in factual_text(body)
    db = Database(config.db_path)
    try:
        db.mark_source_deleted(second.source_hash)
    finally:
        db.close()
    assert service.run()["status"] == "succeeded"
    assert VALUE.format(65) not in factual_text(path.read_text()) and EXTENSION not in factual_text(path.read_text())
    deletion = service.knowledge_preview(key)
    assert deletion["source_changes"]["removed"] == [second.source_hash] and len(deletion["withdrawn_ids"]) == 2
    assert not any(second.source_hash in op["point"]["source_ids"] for op in deletion["operations"])


def test_rollback_knowledge_record_with_pages_and_claims(tmp_path):
    config = load_config(tmp_path)
    initialize(config)
    add_paper(config, "Joint Study", [FACT])
    service = CompilationService(config)
    assert service.run()["status"] == "succeeded"
    page = next(p for p in service.manifest()["pages"] if p["type"] == "method")
    key=page["id"]
    before=(tmp_path/page["path"]).read_bytes()
    plan=service.knowledge_preview(key)
    write=WikiManager._atomic_write
    def fail(path, content):
        if path.name == "manifest.json":
            raise OSError("injected write error")
        write(path, content)
    with patch.object(WikiManager,"_atomic_write", side_effect=fail):
        assert service.run(fusion=(key,plan["preview_token"]))["status"] == "failed"
    assert not synthesis.record_path(tmp_path,key).exists() and (tmp_path/page["path"]).read_bytes()==before


def test_review_api_three_shared_page_types_and_invalid_original(tmp_path):
    config = load_config(tmp_path)
    initialize(config)
    paper, raw = add_paper(config, "Full Corpus Study", [FACT, VALUE.format(70),
        "Mass assignment is an approach to representing uncertainty."])
    assert CompilationService(config).run()["status"] == "succeeded"
    rebuild(config)
    with TestClient(create_app(tmp_path)) as client:
        pages=client.get("/api/wiki/pages").json()["items"]
        for kind in ("method","dataset","topic"):
            item=next(p for p in pages if p["type"] == kind)
            endpoint="/api/wiki/pages/"+str(item["id"])+"/knowledge/"
            preview=client.get(endpoint+"preview").json()
            assert preview["source_ids"]==[paper.source_hash]
            assert preview["operations"]
            token=preview["preview_token"]
            assert client.post(endpoint+"confirm",json={"preview_token":token}).status_code==400
            assert client.post(endpoint+"confirm",json={"preview_token":token,"confirm":True}).status_code==200
            assert not client.get(endpoint+"preview").json()["changed"]
        page=next(p for p in pages if p["type"]=="paper")
        assert client.get("/api/wiki/pages/"+str(page["id"])+"/knowledge/preview").status_code==404
        raw.write_text(raw.read_text()+"\nchanged")
        assert client.get(endpoint+"preview").status_code==409


def test_large_topic_compares_sources_across_batches_and_keeps_full_attribution(tmp_path, monkeypatch):
    from researchwiki.extraction import synthesis as model_synthesis
    from researchwiki.models import StructuredPaper
    config=load_config(tmp_path)
    initialize(config)
    config.ingestion["max_chunk_chars"]=1300
    ids=[]
    for i in range(15):
        sid=f"{i:064x}"
        ids.append(sid)
        db=Database(config.db_path)
        try:
            db.upsert_paper(sid, f"P{i}", [], None, "", "", "INDEXED")
        finally:
            db.close()
        paper=StructuredPaper(title=f"P{i}",source_hash=sid,topics=["Large Topic"],
                              methodology="Provisional extraction findings. " * 12,extraction_mode="deep")
        cache=tmp_path/"data"/"extractions"/(sid+".json")
        cache.parent.mkdir(exist_ok=True,parents=True)
        cache.write_text(json.dumps(paper.to_dict()))
    class Model:
        enabled=True
        def structured(self,system,user):
            entries=json.loads(user.split("\n\n",1)[1])
            assert len(json.dumps(entries,ensure_ascii=False))<=1300
            attributed=sorted({sid for entry in entries for sid in (entry.get("source_ids") or [entry["source_id"]])})
            return {"claims":[{"text":"A provisional observation.","source_ids":attributed}],"open_questions":[]}
    result=model_synthesis.synthesize_topic(config,"Large Topic",llm=Model())
    assert result["input_source_ids"] == ids and result["cross_batch_count"] and result["comparison_scope"]=="cross_batch"
    assert sorted(result["cross_source_ids"])==ids


def test_existing_claim_review_remains_authoritative_after_knowledge_review(tmp_path):
    from researchwiki.verification import ClaimsService
    config = load_config(tmp_path)
    initialize(config)
    paper, raw = add_paper(config, "Reviewer Study", [FACT, EXTENSION])
    original = raw.read_bytes()
    service = CompilationService(config)
    assert service.run()["status"] == "succeeded"
    page = next(p for p in service.manifest()["pages"] if p["type"] == "method")
    key = page["id"]
    plan = service.knowledge_preview(key)
    fact = next(op["point"] for op in plan["operations"] if op["point"]["statement"] == FACT)
    assert service.run(fusion=(key, plan["preview_token"]))["status"] == "succeeded"
    claims = ClaimsService(config)
    claims.review(paper.source_hash, fact["claim_ids"][0], "contradicted", "人工查原文，撤销此陈述。")
    original_audit = claims.load(paper.source_hash)["audit"]
    assert service.run()["status"] == "succeeded"
    body = (tmp_path / page["path"]).read_text()
    assert FACT not in factual_text(body)
    revision = service.knowledge_preview(key)
    assert revision["withdrawn_ids"] == [fact["knowledge_id"]]
    assert service.run(fusion=(key, revision["preview_token"]))["status"] == "succeeded"
    assert claims.load(paper.source_hash)["audit"] == original_audit
    assert raw.read_bytes() == original


def test_version_history_restore_creates_new_revision_and_keeps_audit(tmp_path):
    from researchwiki.verification import ClaimsService
    config = load_config(tmp_path)
    initialize(config)
    paper, raw = add_paper(config, "Initial Study", [FACT])
    service = CompilationService(config)
    assert service.run()["status"] == "succeeded"
    page = next(p for p in service.manifest()["pages"] if p["type"] == "method")
    key = page["id"]
    first = service.knowledge_preview(key)
    assert service.run(fusion=(key, first["preview_token"]))["status"] == "succeeded"
    add_paper(config, "Later Study", [EXTENSION])
    second = service.knowledge_preview(key)
    assert service.run(fusion=(key, second["preview_token"]))["status"] == "succeeded"
    record = synthesis.read_record(tmp_path, key)
    assert synthesis.revision_snapshot(record, 1)["points"] == record["snapshots"]["1"]["points"]
    assert synthesis.history(record)["current_revision"] == 2
    assert all(v["snapshot_available"] for v in synthesis.history(record)["items"])
    restore = service.knowledge_restore_preview(key, 1)
    assert restore["can_restore"] and restore["removed"]
    original_bytes = raw.read_bytes()
    audit = ClaimsService(config).load(paper.source_hash)["audit"]
    assert service.run(restore=(key, 1, "stale"))["status"] == "failed"
    assert service.run(restore=(key, 1, restore["preview_token"]))["status"] == "succeeded"
    current = synthesis.read_record(tmp_path, key)
    assert current["revision"] == 3 and current["history"][-1]["restored_from"] == 1
    assert current["points"] == synthesis.revision_snapshot(current, 1)["points"]
    assert len(synthesis.revision_snapshot(current, 2)["points"]) > len(current["points"])
    assert raw.read_bytes() == original_bytes
    assert ClaimsService(config).load(paper.source_hash)["audit"] == audit
    claim_id = current["points"][0]["claim_ids"][0]
    ClaimsService(config).review(paper.source_hash, claim_id, "contradicted", "Reviewed withdrawal")
    # Historical data may be read, but a withdrawn claim cannot be resurrected.
    blocked = service.knowledge_restore_preview(key, 2)
    assert not blocked["can_restore"] and blocked["invalid_ids"]
    assert service.run(restore=(key, 2, blocked["preview_token"]))["status"] == "failed"
    assert synthesis.read_record(tmp_path, key)["revision"] == 3


def test_legacy_history_has_no_invented_snapshot():
    legacy = {"entity_id": "method:example", "revision": 2, "points": [], "sources": [],
              "history": [{"revision": 1}, {"revision": 2}]}
    items = synthesis.history(legacy)["items"]
    assert items[0]["snapshot_available"] and not items[1]["snapshot_available"]
    import pytest
    with pytest.raises(ValueError):
        synthesis.revision_snapshot(legacy, 1)


def test_review_improvements_and_condition_changes_without_merging_versions(tmp_path):
    config = load_config(tmp_path)
    initialize(config)
    scores = ["Evidence Fusion achieves 80 percent on the development split.",
              "Evidence Fusion achieves 76 percent on the test split."]
    baseline = "Evidence Fusion combines independently estimated belief masses."
    extension = "Fusion V2 extends Evidence Fusion and uses a separately learned gate."
    def register(title, sentences, split):
        entities = [{"type": "method", "name": "Evidence Fusion"}]
        source(config, title + "\n\n" + "\n".join(sentences), title=title,
               methodology=baseline, methods=[EntityMention("Evidence Fusion"), EntityMention("Fusion V2")],
               claims=[{"claim_type": "method", "statement": s, "evidence": {"quote": s},
                        "entities": entities + ([{"type":"method","name":"Fusion V2"}] if s == extension else []),
                        "attributes": {"split": split} if s in scores else {}} for s in sentences])
    register("Base Evaluation", [baseline, scores[0]], "development")
    svc = CompilationService(config)
    assert svc.run()["status"] == "succeeded"
    key = next(p["id"] for p in svc.manifest()["pages"] if p["title"] == "Evidence Fusion")
    initial = svc.knowledge_preview(key)
    assert svc.run(fusion=(key, initial["preview_token"]))["status"] == "succeeded"
    register("Variant Evaluation", [extension, scores[1]], "test")
    for statement, operation in [(extension, "IMPROVEMENT"), (scores[1], "CONDITION")]:
        plan = svc.knowledge_preview(key)
        item = next(op for op in plan["operations"] if op["point"]["statement"] == statement)
        assert item["operation"] == operation
        assert svc.run(fusion=(key, plan["preview_token"], item["point"]["knowledge_id"]))["status"] == "succeeded"
    record = synthesis.read_record(tmp_path, key)
    assert record["history"][-1]["operations"]["CONDITION"] == 1
    assert record["history"][-2]["operations"]["IMPROVEMENT"] == 1
    restore = svc.knowledge_restore_preview(key, 1)
    assert restore["can_restore"] and {p["statement"] for p in restore["removed"]} == {extension, scores[1]}
    assert svc.run(restore=(key, 1, restore["preview_token"]))["status"] == "succeeded"


def test_new_application_reuses_valid_prior_method_article_and_updates_studies(tmp_path):
    from researchwiki.wiki import refine

    config = load_config(tmp_path)
    initialize(config)
    first, _ = add_paper(config, "Founding Study", [FACT])
    svc = CompilationService(config)
    assert svc.run()["status"] == "succeeded"
    key = next(p["id"] for p in svc.manifest()["pages"] if p["title"] == "Evidence Fusion")
    spec = svc._knowledge_spec(key)
    owner, claim = spec["claims"][0]
    span = claim["evidence"]
    ref = refine._ref(owner, owner.document.pages[0], span["char_start"], span["char_end"], "Method", claim["claim_id"])
    identity = refine.identity(config, spec)
    record = {"identity": identity, "items": [{"text": FACT, "field": "principle",
              "source_ids": [owner.source_id], "refs": [ref]}]}
    folder = refine.cache_dir(config, key)
    folder.mkdir(parents=True, exist_ok=True)
    (folder/(identity + ".json")).write_text(refine.wire({"article": record, "checksum": refine.digest(record)}))
    assert svc.run()["status"] == "succeeded"

    added, _ = add_paper(config, "Application Study", ["We use Evidence Fusion for classification."])
    # An offline application-only refresh needs no new model client.
    assert {"id": key, "status": "incremental"} in svc.refresh_related_articles(added.source_hash, None)
    assert svc.run()["status"] == "succeeded"
    page = next(p for p in svc.manifest()["pages"] if p["id"] == key)
    assert page["refinement_status"] == "incremental" and page["article_sources"] == [first.source_hash]
    body = (tmp_path/page["path"]).read_text()
    assert f"[[paper:{added.source_hash}|Application Study]] · 采用方法" in body and "已核对的 1 篇" in body
    assert svc.inventory()["input_digest"] == svc.manifest()["input_digest"]

    # A genuine new mechanism must not get mistaken for another ordinary application.
    add_paper(config, "Mechanism Study", ["Evidence Fusion uses a separate probability graph."])
    assert svc.run()["status"] == "succeeded"
    assert next(p for p in svc.manifest()["pages"] if p["id"] == key)["refinement_status"] == "outdated"
