import hashlib
import json
from pathlib import Path

from fastapi.testclient import TestClient

from researchwiki.app import ingest, rebuild
from researchwiki.compilation import CompilationService
from researchwiki.config import load_config
from researchwiki.web import create_app
from researchwiki.wiki import refine


class PaperWriter:
    enabled = True

    def __init__(self):
        self.calls = 0

    def generate(self, system, user, **kwargs):
        self.calls += 1
        payload = json.loads(user)
        if "items" in payload:
            return json.dumps({"reviews":[{"item":1,"supported":True,"refs":[1]}]})
        return json.dumps({"items":[{"field":"overview","text":"The encoder combines both directions.","refs":[1]},
                                    {"field":"limitations","text":"All datasets are identical.","refs":[1]}]})


def test_derived_article_cache_raw_only_claims_notes_and_failed_refresh(tmp_path):
    doc = tmp_path / "method.md"
    doc.write_text("# A Directional Encoder\n## Abstract\nThe encoder combines both directions.\n")
    sid = hashlib.sha256(doc.read_bytes()).hexdigest()
    cfg = load_config(tmp_path)
    ingest(cfg, doc, quality_mode="basic")
    service = CompilationService(cfg)
    key = "paper:" + sid
    old = service.manifest()["pages"][0]
    path = tmp_path / old["path"]
    before = path.read_text()
    from researchwiki.wiki.manager import NOTE_START
    path.write_text(before.replace(NOTE_START, NOTE_START + "\nKeep my annotation."))
    model = PaperWriter()
    result = service.refresh_article(key, model)
    assert result["rejected"] == 1 and model.calls == 2
    assert service.refresh_article(key,model)["status"] == "cached" and model.calls == 2
    assert service.run()["status"] == "succeeded"
    assert "Keep my annotation." in path.read_text() and "All datasets are identical." not in path.read_text()
    page = service.manifest()["pages"][0]
    assert not page["claims"] and len(page["refined_evidence"]) == 1
    rebuild(cfg)
    with TestClient(create_app(tmp_path)) as client:
        index = client.get("/api/wiki/pages").json()["items"]
        detail = client.get("/api/wiki/pages/"+str(index[0]["id"])).json()
        ref = next(r for r in detail["sources"] if r.get("confidence") == "derived_attribution")
        assert ref["citation_index"] == 1 and client.get(ref["evidence_url"]).status_code == 200
    cfg.llm["model"]="updated-model"
    class Failure(PaperWriter):
        def generate(self,*args,**kwargs):
            raise RuntimeError("unavailable")
    import pytest
    with pytest.raises(RuntimeError):
        service.refresh_article(key, Failure())
    assert service.run()["status"] == "succeeded" and "refined_items" not in service.manifest()["pages"][0]
    assert len(list(refine.cache_dir(cfg,key).glob("*.json"))) == 1


def test_corrupt_source_does_not_publish_derived_article(tmp_path):
    doc=tmp_path/"paper.md"
    doc.write_text("# Test Method\n## Abstract\nThe encoder combines both directions.\n")
    cfg=load_config(tmp_path)
    ingest(cfg,doc,quality_mode="basic")
    sid=hashlib.sha256(doc.read_bytes()).hexdigest()
    service=CompilationService(cfg)
    assert service.refresh_article("paper:"+sid,PaperWriter())["items"]
    src=next((tmp_path/"raw/papers").glob("*"))
    src.write_text("altered")
    assert service.run()["status"] == "failed"


def test_equivalence_cannot_join_variants_numbers_or_conflicting_conditions():
    from researchwiki.wiki.synthesis import fuse_paraphrases
    refs = [{"source_id":"a","claim_id":"one"},{"source_id":"b","claim_id":"two"}]
    points=[{"field":"principle","relation":"complementary","text":text,"refs":[i]} for i,text in
            enumerate(["The encoder reads both ways.","Information flows in both directions."],1)]
    group=lambda *_:{"groups":[[1,2]]}
    assert fuse_paraphrases(points,refs,group,{})[0]["refs"] == [1,2]
    claims={k:{"attributes":{"split":v},"evidence":{"quote":"Used the "+v+" split."}}
            for k,v in [("one","train"),("two","test")]}
    assert fuse_paraphrases(points,refs,group,claims)==points
    for field,value in [("relation","improvement"),("text","Accuracy reached 90%."),("field","variants")]:
        changed=[{**p,field:value} for p in points]
        assert fuse_paraphrases(changed,refs,group,{})==changed
