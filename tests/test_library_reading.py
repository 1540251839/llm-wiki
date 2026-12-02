import hashlib

from fastapi.testclient import TestClient
import pymupdf

from researchwiki.app import ingest
from researchwiki.config import load_config
from researchwiki.web import create_app


def make_paper(root, title, repeated=False):
    path = root / (title + ".pdf")
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=400, height=500)
        page.insert_text((40, 60), title)
        page.insert_text((45, 100), "Abstract: We study local reading of precise paper selections.")
        page.insert_text((45, 150), "Figure 1: Local reader architecture.")
        if repeated:
            page.insert_text((45, 200), "Figure 1: Local reader architecture.")
        pdf.new_page()
        pdf.save(path)
    assert ingest(load_config(root), path, quality_mode="basic")["status"] == "indexed"
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_library_batch_is_atomic_and_reading_progress_is_independent(tmp_path):
    a = make_paper(tmp_path, "First paper")
    b = make_paper(tmp_path, "Second paper")
    client = TestClient(create_app(tmp_path))
    prefs = {"source_ids":[a, b], "reading_state":"studied", "favorite":True, "add_tags":["Reader"]}
    assert client.patch("/api/library/papers", json={**prefs, "source_ids":[a,"missing"]}).status_code == 404
    assert client.get("/api/documents?reading_state=unread").json()["total"] == 2
    assert client.patch("/api/library/papers", json=prefs).json() == {"updated":2}
    assert client.put(f"/api/documents/{a}/reading-position", json={"page":2,"total":2}).status_code == 200
    assert client.put(f"/api/documents/{a}/reading-position", json={"page":3,"total":2}).status_code == 422
    assert client.get(f"/api/documents/{a}/reading").json()["library"]["reading_state"] == "studied"
    rows = client.get("/api/documents?tag=reader&favorite=true&reading_state=studied&page_size=1").json()
    assert len(rows["items"]) == 1 and rows["total"] == 2
    assert client.patch("/api/library/papers", json={"source_ids":[a], "remove_tags":["READER"]}).status_code == 200
    assert client.get("/api/documents?tag=Reader").json()["total"] == 1


def test_reader_checks_selected_span_and_isolates_interpretation(tmp_path, monkeypatch):
    sid = make_paper(tmp_path, "Selection paper", repeated=True)
    app = create_app(tmp_path)
    client = TestClient(app)
    url = f"/api/documents/{sid}/reading/selection"
    quote = "local reading of precise paper selections."
    request = {"page":1,"quote":quote}
    assert client.post(url,json={"page":1,"quote":"nonexistent text"}).status_code == 422
    assert client.post(url,json={"page":1,"quote":"Figure 1: Local reader architecture."}).status_code == 422
    checked=client.post(url,json=request).json()
    e=checked["evidence"]
    assert e["evidence_text"] == quote and e["source_id"] == sid
    assert client.get(f"/api/documents/{sid}/evidence",params={"page":1,"start":e["char_start"],"end":e["char_end"]}).json()["text"] == quote
    def generate(self, system, user, **kwargs):
        assert "precise paper selections" in user and "selected term" in user
        return "这段描述如何定位读者选中的论文原文。"
    monkeypatch.setattr("researchwiki.llm.client.LLMClient.enabled", property(lambda self: True))
    monkeypatch.setattr("researchwiki.llm.client.LLMClient.generate", generate)
    answer = client.post(url,json={**request,"action":"ask","question":"selected term?"}).json()
    assert answer["kind"]=="interpretation" and answer["answer"] and answer["evidence"] == e
    raw = next((app.state.config.root/"raw"/"papers").glob(sid+"*.pdf"))
    raw.write_bytes(raw.read_bytes()+b"changed")
    assert client.post(url,json=request).status_code==409


def test_region_preview_text_and_explicit_visual_payload(tmp_path, monkeypatch):
    from base64 import b64decode
    sid = make_paper(tmp_path, "Inspect local figures")
    client = TestClient(create_app(tmp_path))
    url = f"/api/documents/{sid}/reading/region"
    req = {"page":1,"rect":[.08,.245,.63,.31],"kind":"figure"}
    for key in ("RW_READER_VISION_KEY","RW_READER_VISION_MODEL","RW_READER_VISION_BASE_URL"):
        monkeypatch.delenv(key, raising=False)
    preview = client.post(url,json=req).json()
    assert preview["source_hash_verified"] and not preview["vision_available"]
    assert "Local reader architecture" in preview["selected_text"]
    assert client.post(url,json={**req,"action":"vision"}).status_code == 409
    assert client.post(url,json={**req,"rect":[0,0,1,1],"action":"vision"}).status_code == 422
    assert client.post(url,json={**req,"page":2,"action":"explain"}).json()["basis"] == "unreadable"
    monkeypatch.setenv("RW_READER_VISION_KEY","fixture-only")
    monkeypatch.setenv("RW_READER_VISION_MODEL","vision-test")
    monkeypatch.setenv("RW_READER_VISION_BASE_URL","https://visual.invalid/v1")
    calls=[]
    def generate(self, system, user, **kwargs):
        calls.append(self.model)
        assert self.api_key=="fixture-only" and self.base_url=="https://visual.invalid/v1"
        image = pymupdf.Pixmap(b64decode(user[1]["image_url"]["url"].split(",")[1]))
        assert image.width < 800 and image.height < 100
        return "图中示意阅读器架构。"
    monkeypatch.setattr("researchwiki.llm.client.LLMClient.generate",generate)
    assert client.post(url,json=req).json()["vision_available"] and not calls
    result = client.post(url,json={**req,"action":"vision"}).json()
    assert calls==["vision-test"] and result["basis"]=="image"


def test_verified_note_reopens_at_selected_page(tmp_path):
    sid = make_paper(tmp_path, "Read annotations")
    client = TestClient(create_app(tmp_path))
    prefix=f"/api/documents/{sid}/reading"
    quote="precise paper selections"
    evidence=client.post(prefix+"/selection",json={"page":1,"quote":quote}).json()["evidence"]
    note=client.post("/api/research-notes",json={"origin":"human","note_kind":"interpretation","title":"Selection",
                     "content":"我的笔记 [1]","citations":[{"citation_index":1,"provenance":[evidence]}],
                     "wiki_page_keys":["paper:"+sid]})
    assert note.status_code in (200,201), note.text
    mark=client.get(prefix+"/annotations?page=1").json()["items"][0]
    assert (mark["start"],mark["end"],mark["quote"])==(evidence["char_start"],evidence["char_end"],quote)
    assert client.get(prefix+"/annotations?page=2").json()["items"]==[]


def test_pdf_js_copy_ligature_maps_to_exact_original_character():
    from researchwiki.web.reader_tools import match_selection
    text = "The ofﬁcial text."
    start, end = match_selection(text, "official", None, None)
    assert text[start:end] == "ofﬁcial"
