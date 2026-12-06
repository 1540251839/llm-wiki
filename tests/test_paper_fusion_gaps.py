import copy
import hashlib
import json
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from researchwiki.app import ingest
from researchwiki.config import load_config
from researchwiki.extraction.paper import ExtractionChunk, supplement_paper
from researchwiki.extraction.paper_fusion import chunk_roles, paper_knowledge
from researchwiki.models import EntityMention, StructuredPaper
from researchwiki.parsing.registry import document_parser_identity, parse_document
from researchwiki.verification.claims import verify_paper
from researchwiki.web.app import create_app

FIRST = "We compute a compressed representation for every observed event."
LAST = "Finally, we use a linear classifier to combine the two vectors."
OUTSIDE = "We compute the baseline scores exclusively for a held-out domain."
CONTENT = ("A Study of Compositional Signals\n\n1 Introduction\n\nWe study event representations.\n\n"
           "2 Methods\n\n" + FIRST + "\n\n2.1 Decision Layer\n\n" + LAST + "\n\n"
           "3 Experiments\n\n" + OUTSIDE + "\n\nReferences\n\n" + OUTSIDE)


def source(tmp_path):
    original = tmp_path / "compositional.txt"
    original.write_text(CONTENT, encoding="utf-8")
    doc = parse_document(original)
    paper = StructuredPaper(title="A Study of Compositional Signals", source_hash=hashlib.sha256(original.read_bytes()).hexdigest(),
                            methods=[EntityMention("EventNet")], methodology="已有技术解释。",
                            extraction_meta=document_parser_identity(doc))
    return original, paper, doc


def detail(doc, text, quote, name="EventNet", field="mechanism"):
    a = doc.pages[0].text.index(quote)
    return {"kind": "method", "field": field, "entity": name, "text": text, "chunk_id": "c",
            "evidence": {**document_parser_identity(doc), "page": 1, "char_start": a,
                         "char_end": a + len(quote), "quote": quote}}


def test_paper_projection_preserves_raw_items_and_conditions(tmp_path):
    _, paper, doc = source(tmp_path)
    paper.knowledge_details = [
        detail(doc, "采用压缩表示。", FIRST), detail(doc, "使用压缩表示。", FIRST),
        detail(doc, "使用压缩表示。", LAST), detail(doc, "使用压缩表示。", FIRST, "EventNet-v2"),
        detail(doc, "未使用压缩表示。", FIRST),
    ]
    stale = detail(doc, "伪造的位置。", FIRST)
    stale["evidence"]["char_start"] += 1
    paper.knowledge_details.append(stale)
    one = StructuredPaper("x", datasets=[EntityMention("Events", usage_status="training")])
    two = StructuredPaper("x", datasets=[EntityMention("Events", usage_status="testing")])
    paper.extraction_meta["chunk_entity_roles"] = chunk_roles([one,two], [ExtractionChunk("a",""),ExtractionChunk("b","")])
    before = copy.deepcopy(paper.to_dict())
    result = paper_knowledge(paper, doc)
    groups = {group["entity"]: group for group in result["entities"]}
    assert set(groups) == {"EventNet", "EventNet-v2", "Events"}
    assert groups["Events"]["roles"] == [{"role":"training","chunk_id":"a"}, {"role":"testing","chunk_id":"b"}]
    assert len(groups["EventNet"]["points"]) == 3
    assert groups["EventNet"]["points"][0]["readings"] == ["采用压缩表示。", "使用压缩表示。"]
    assert paper.to_dict() == before


def test_original_step_inventory_does_not_depend_on_extraction(tmp_path):
    _, paper, doc = source(tmp_path)
    first = paper_knowledge(paper, doc)["mechanisms"]
    assert [s["label"] for s in first] == [FIRST, LAST]
    assert {s["state"] for s in first} == {"missing"}
    paper.knowledge_details = [detail(doc, "先计算表示。", FIRST)]
    paper.claims = [{"statement":LAST, "claim_type":"method", "evidence":{"quote":LAST}}]
    bundle = verify_paper(paper, doc, paper.source_hash)
    steps = paper_knowledge(paper, doc, bundle)["mechanisms"]
    assert [s["id"] for s in steps] == [s["id"] for s in first]
    assert [s["state"] for s in steps] == ["located", "supported"]
    bundle["extraction_digest"] = "stale"
    assert paper_knowledge(paper, doc, bundle)["mechanisms"][1]["state"] == "missing"


class Model:
    enabled = True
    provider = "fixture"
    model = "fixture"

    def __init__(self):
        self.inputs = []

    def structured(self, system, user):
        self.inputs.append(user)
        return {"methods":[{"name":"EventNet","role":"invented role"}], "methodology":"overwrite",
                "contributions":["invented contribution"], "claims":[],
                "knowledge_details":[{"kind":"method","entity":"EventNet","field":"workflow",
                                      "text":"使用线性分类器组合两组向量。","quote":LAST},
                                     {"kind":"method","entity":"Unrelated","field":"workflow",
                                      "text":"无关。","quote":OUTSIDE}]}


def test_gap_reread_sends_only_target_with_checkpoint_and_preserves_previous(tmp_path):
    _, paper, doc = source(tmp_path)
    focus = "gap:" + paper_knowledge(paper, doc)["mechanisms"][1]["id"]
    llm = Model()
    with pytest.raises(ValueError, match="定位已失效"):
        supplement_paper(doc, paper, llm, "gap:" + "0"*24)
    assert not llm.inputs
    patched = supplement_paper(doc, paper, llm, focus, checkpoint_dir=tmp_path/"checkpoints")
    assert len(llm.inputs) == 1 and LAST in llm.inputs[0] and OUTSIDE not in llm.inputs[0] and FIRST not in llm.inputs[0]
    assert patched.methodology == paper.methodology and patched.contributions == paper.contributions
    assert patched.methods == paper.methods and not paper.knowledge_details
    assert [row["evidence"]["quote"] for row in patched.knowledge_details] == [LAST]
    assert patched.extraction_meta["last_supplement"]["scope"] == "mechanism_span"
    supplement_paper(doc, paper, llm, focus, checkpoint_dir=tmp_path/"checkpoints")
    assert len(llm.inputs) == 1
    with pytest.raises(ValueError, match="已失效"):
        supplement_paper(doc, patched, llm, focus)
    assert len(llm.inputs) == 1


@pytest.mark.parametrize("ref,quote,expected", [
    ("TARGET", "", 1), ("INVENTED", "", 0), ("TARGET", OUTSIDE, 0),
])
def test_one_explicit_reference_binds_only_to_the_selected_original(tmp_path, ref, quote, expected):
    _, paper, doc = source(tmp_path)
    focus = "gap:" + paper_knowledge(paper, doc)["mechanisms"][1]["id"]

    class RefModel(Model):
        def structured(self, system, user):
            return {"knowledge_details": [{"kind": "paper", "field": "workflow", "text": "线性分类。",
                                            "source_ref":ref, "quote":quote}]}

    updated = supplement_paper(doc, paper, RefModel(), focus)
    stats = updated.extraction_meta["last_supplement"]["mechanism_reread"]
    assert stats["located_details"] == expected
    assert all(row["evidence"]["quote"] == LAST for row in updated.knowledge_details)
    assert updated.claims == paper.claims
    assert stats["status"] == ("located" if expected else "no_grounded_result")


def test_partial_pdf_lines_and_generic_captions_are_not_steps(tmp_path):
    _, paper, doc = source(tmp_path)
    changed = CONTENT.replace(LAST, "to capture relevant linguistic phenomena.\nFigure 2: Our EventNet model.\n" + LAST)
    path = tmp_path / "split.txt"
    path.write_text(changed)
    paper.source_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    doc = parse_document(path)
    assert [r["label"] for r in paper_knowledge(paper, doc)["mechanisms"]] == [FIRST, LAST]


def test_web_replays_current_source_before_preview_and_queue(tmp_path):
    raw, paper, doc = source(tmp_path)
    cfg = load_config(tmp_path)
    ingest(cfg,raw, quality_mode="basic")
    endpoint = "/api/documents/" + paper.source_hash
    with patch("researchwiki.web.app._drain_ingest_queue"), patch("researchwiki.web.app.LLMClient"), TestClient(create_app(tmp_path)) as client:
        assert client.get(endpoint + "/knowledge").json()["mode"] == "basic"
        cache = tmp_path/"data"/"extractions"/(paper.source_hash+".json")
        cache.write_text(json.dumps(paper.to_dict()))
        report = client.get(endpoint + "/knowledge").json()
        step = next(row for row in report["mechanisms"] if row["label"] == LAST)
        focus = "gap:" + step["id"]
        url = endpoint + "/supplement?focus=" + focus
        headers = {"X-RW-Config-Action":"1"}
        assert client.post(url,headers=headers).json()["job"]["focus"] == focus
        paper.knowledge_details = [detail(doc,"已有定位。",LAST)]
        cache.write_text(json.dumps(paper.to_dict()))
        assert client.post(url,headers=headers).status_code == 409
        assert client.post(endpoint + "/supplement?focus=gap:../raw",headers=headers).status_code == 422
        record = client.get(endpoint).json()
        (tmp_path / record["raw_ref"]).write_text("changed")
        assert client.get(endpoint + "/knowledge").status_code == 409


def test_dataset_steps_exclude_other_studies_hypotheses_and_methods(tmp_path):
    raw, paper, _ = source(tmp_path)
    own = "We generated the NorthSet samples by rewriting each original response."
    prior = "Jones et al. collected NorthSet samples by rewriting each response."
    hypothetical = "We could label NorthSet examples using a future annotation protocol."
    unrelated = "We compute vector embeddings for every observed NorthSet sample."
    caption = "Each example was independently labelled by two trained annotators."
    raw.write_text("1 Introduction\n\nWe describe our corpus.\n\n2 Dataset Construction\n\n"
                   + "\n\n".join((own,prior,hypothetical,unrelated,"3 Model","Figure 1: Annotation workflow. "+caption,
                                 "4 Related Work","4.1 Annotation Protocol","We created unrelated labels for an external corpus.")))
    paper.source_hash = hashlib.sha256(raw.read_bytes()).hexdigest()
    doc = parse_document(raw)
    rows = [r for r in paper_knowledge(paper, doc)["mechanisms"] if r["kind"] == "dataset"]
    assert {r["label"] for r in rows} == {own,caption}
    assert all(doc.pages[0].text[r["evidence"]["char_start"]:r["evidence"]["char_end"]] == r["evidence"]["quote"] for r in rows)


def test_dataset_supplement_limits_ownership_and_preserves_old_values(tmp_path):
    raw, paper, _ = source(tmp_path)
    own = "We generated NorthSet examples by rewriting each original response."
    raw.write_text("1 Introduction\n\nWe study examples.\n\n2 Dataset Construction\n\n"+own)
    paper.datasets = [EntityMention("NorthSet", statistics="42", usage_status="testing")]
    paper.experiment_info, paper.findings, paper.metrics = "saved setup", ["saved results"], ["F1"]
    paper.source_hash = hashlib.sha256(raw.read_bytes()).hexdigest()
    doc = parse_document(raw)
    step, = paper_knowledge(paper, doc)["mechanisms"]

    class DataModel(Model):
        def structured(self, system, user):
            return {"methods":["OtherNet"], "datasets":[{"name":"NorthSet","statistics":"300","usage_status":"training"}],
                    "experiment_info":"new", "metrics":["other"], "findings":["new"],
                    "knowledge_details":[{"kind":kind,"entity":name,"field":field,"text":"逐条改写原始回复。",
                                          "source_ref":"TARGET","quote":""} for kind,name,field in
                                         (("dataset","NorthSet","construction"),("dataset","OtherSet","construction"),
                                          ("dataset","NorthSet","size"),("method","OtherNet","mechanism"),
                                          ("paper","","result"),("paper","","workflow"))]}
    after = supplement_paper(doc, paper, DataModel(), "gap:"+step["id"])
    assert after.datasets == paper.datasets and after.methods == paper.methods and after.metrics == paper.metrics
    assert after.findings == paper.findings and after.experiment_info == paper.experiment_info
    assert [(r["kind"], r["entity"], r["field"]) for r in after.knowledge_details] == [
        ("dataset","NorthSet","construction"), ("paper","","workflow")]
    assert paper_knowledge(after, doc)["mechanisms"][0]["state"] == "located"
