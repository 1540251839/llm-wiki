"""Read-only indexed preview, independent parent verification and QA diagnostic rendering."""
import hashlib
from pathlib import Path
import shutil
import sqlite3
import subprocess

import pytest
from fastapi.testclient import TestClient

from researchwiki.app import ingest
from researchwiki.config import load_config
from researchwiki.index.database import Database
from researchwiki.web.app import create_app


@pytest.fixture
def indexed(tmp_path):
    paper = tmp_path / "methods.md"
    paper.write_text("# Auditing Evidence\n\n## Methods\n\n" + ("🌱 数据方法 observe AlphaBeta and parent boundaries. " * 160))
    cfg = load_config(tmp_path)
    ingest(cfg, paper, quality_mode="basic")
    sid = hashlib.sha256(paper.read_bytes()).hexdigest()
    app = create_app(tmp_path)
    with TestClient(app) as client:
        yield client, sid, cfg, paper


def test_read_only_chunk_preview_paginates_and_roundtrips(indexed, monkeypatch):
    client, sid, cfg, paper = indexed
    from researchwiki.parsing import pdf
    original, calls = pdf.parse_file, []

    def count(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(pdf, "parse_file", count)
    base = f"/api/documents/{sid}/chunks"
    first = client.get(base, params={"limit": 4}).json()
    assert len(calls) == 1
    assert first["total"] > 4 and len(first["items"]) == 4
    second = client.get(base, params={"limit": 4, "offset": 4}).json()
    assert second["items"][0]["chunk_index"] == first["items"][-1]["chunk_index"] + 1
    assert first["pagination"] == "logical" and "raw_path" not in str(first)
    for item in first["items"]:
        source = paper.read_text()
        assert item["content"] == source[item["char_start"]:item["char_end"]]
        parent = first["parents"][item["parent_chunk_id"]]
        assert parent["text"] == source[parent["char_start"]:parent["char_end"]]
        assert parent["char_start"] <= item["char_start"] < item["char_end"] <= parent["char_end"]
        ev = client.get(f"/api/documents/{sid}/evidence", params=dict(page=item["page_number"],
            start=item["char_start"], end=item["char_end"], parser_id=item["parser_id"], parser_version=item["parser_version"]))
        assert ev.json()["text"] == item["content"]
    assert client.get(base, params={"limit": 21}).status_code == 422
    assert client.post(base).status_code == 405
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        db = Database(cfg.db_path, readonly=True)
        try:
            db.conn.execute("DELETE FROM source_chunks")
        finally:
            db.close()
    client.app.state.config.retrieval["diagnostics"] = False
    assert client.get(base).status_code == 404
    assert client.get(f"/api/documents/{sid}").json()["chunk_preview_enabled"] is False


@pytest.mark.parametrize("damage", ["index_version", "parser", "slice", "page_digest", "file", "parent", "deleted"])
def test_chunk_preview_rejects_invalid_identity_and_keeps_verified_child(indexed, damage):
    client, sid, cfg, _ = indexed
    db = Database(cfg.db_path)
    try:
        if damage == "parent":
            db.conn.execute("UPDATE source_parent_chunks SET content='stale parent' WHERE source_id=?", (sid,))
        elif damage == "file":
            Path(db.get_source(sid)["raw_path"]).write_text("Changed content")
        elif damage == "deleted":
            db.conn.execute("UPDATE sources SET deleted_at='2026-01-02' WHERE id=?", (sid,))
        elif damage == "index_version":
            db.conn.execute("DELETE FROM source_chunk_index_state WHERE source_id=?", (sid,))
        else:
            col = {"parser":"parser_id", "slice":"content", "page_digest":"page_digest"}[damage]
            db.conn.execute(f"UPDATE source_chunks SET {col}='invalid' WHERE source_id=?", (sid,))
        db.conn.commit()
    finally:
        db.close()
    response = client.get(f"/api/documents/{sid}/chunks")
    if damage == "parent":
        assert response.status_code == 200
        assert response.json()["items"] and response.json()["parents"] == {}
        assert "stale parent" not in response.text
    else:
        assert response.status_code == (404 if damage == "deleted" else 409)
        assert "content" not in response.json()


def test_frontend_chunk_selection_pagination_unicode_and_evidence_stages():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required for UI behavior")
    asset = Path(__file__).parents[1] / "researchwiki/web/static/chunk-diagnostics.js"
    script = r"""
const assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");
const sandbox = {window:{}, URLSearchParams,
  escapeHTML:s=>String(s ?? "").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;")};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);
const ui = sandbox.window.ResearchDiagnostics, calls = [];
const page = {items:[{page_number:1,chunk_index:0,content:"<test>",section:"<heading>",
  char_start:2,char_end:8,parent_chunk_id:"p",parser_id:"text",parser_version:"1",splitter_tier:"legacy"}],
  total:9,limit:8,pagination:"logical",parents:{p:{text:"🌱你<test>tail",char_start:0,char_end:12}}};
sandbox.api=async path=>{calls.push(path); return page;};
const buttons={}; const body={isConnected:true,innerHTML:"",textContent:"",
  insertAdjacentHTML(_,str){this.innerHTML+=str;},querySelector(s){return buttons[s] ||= {};}};
const outer={open:false,addEventListener(_,f){this.toggle=f;}};
const container={querySelector:s=>s==="details"?outer:body};
(async()=>{
  ui.mount(container,"abc");
  assert.equal(calls.length,0);
  outer.open=true;outer.toggle();await new Promise(r=>setImmediate(r));
  assert.match(body.innerHTML,/🌱你<mark>&lt;test&gt;<\/mark>tail/);
  assert.match(body.innerHTML,/&lt;heading&gt;/);
  assert.match(body.innerHTML,/parser_id=text&amp;parser_version=1/);
  buttons["[data-next]"].onclick();await new Promise(r=>setImmediate(r));
  assert.match(calls[1],/offset=1$/);
  const out=ui.trace([{stage:"evidence_selection",candidates:3,selected:2,extra_model_calls:0,covered_sections:["method"]},
    {stage:"evidence_flow",items:[
      {title:"<A>",signals:["fts","source_vector"],rrf_ranks:{fts:2},expansion:"parent",locator:"page:2#chars=35-88",
       claim_id:"a<b",cited:true,in_context:true,citation_index:1},
      {title:"B",in_context:true,cited:false},{title:"C",in_context:false,cited:false}]}]);
  for (const marker of ["新增模型请求 0 次","涉及方法","&lt;A&gt;","RRF 各路名次 BM25 #2","已扩展父块","正文已引 [1]",
    "已入上下文，正文未引","已召回，未入上下文","第 2 页 · 字符 35–88","论断 a&lt;b","原文向量"]) assert.ok(out.includes(marker),marker);
  assert.match(ui.trace([{stage:"evidence_selection",status:"fallback",selected:3}]),/沿用已核对证据的候选顺序/);
  assert.equal(ui.trace([{stage:"parallel_retrieval",status:"completed"}]), "");
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
    subprocess.run([node, "-e", script, str(asset)], check=True)
