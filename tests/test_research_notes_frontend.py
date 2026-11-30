"""Source-note capture UI contract, with a controlled browser stub."""
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).parents[1] / "researchwiki/web/static"


def test_research_notes_markup_and_static_wiring():
    markup = (ROOT / "index.html").read_text(encoding="utf-8")
    code = (ROOT / "app.js").read_text(encoding="utf-8")
    assert 'id="research-note-dialog"' in markup
    assert 'id="research-note-list"' in markup
    assert 'data-view="notes"' in markup and 'id="notes-workspace-detail"' in markup
    assert 'window.ResearchNotes?.refreshWorkspace()' in code
    assert '/assets/research-notes.js' in markup
    assert 'window.ResearchNotes?.answerAction(value, result)' in code
    assert 'window.ResearchNotes?.reset()' in code


def test_note_capture_draft_contains_question_and_source_refs():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required for client-side note test")
    js = ROOT / "research-notes.js"
    harness = r"""
const assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs');
const nodes=new Map();
function item(id){
  if(!nodes.has(id))nodes.set(id,{
    id,value:'',textContent:'',innerHTML:'',disabled:false,
    classList:{toggle(){},add(){},remove(){}},
    focus(){},addEventListener(name,fn){this[name]=fn;},
    setAttribute(){},removeAttribute(){},showModal(){this.visible=true;},close(){this.visible=false;}
  });
  return nodes.get(id);
}
const sandbox={
  clearTimeout,setTimeout,Event,
  window:{confirm:()=>true},
  document:{getElementById:item,createElement:tag=>({
     className:'',innerHTML:'',querySelector:()=>({addEventListener(name,fn){this[name]=fn;}}),
     queryButton:null
  })},
  escapeHTML:value=>String(value).replaceAll('&','&amp;').replaceAll('<','&lt;'),
  formatDate:value=>value,
  toast:()=>{},
  api:async()=>({items:[],total:0})
};
// Intercept the created node so the actual Save click is exercised.
sandbox.document.createElement=tag=>{
  const node={className:'',innerHTML:'',button:{addEventListener(name,fn){this[name]=fn;}},querySelector(s){return this.button;}};
  return node;
};
vm.runInNewContext(fs.readFileSync(process.argv[1],'utf8'),sandbox);
const host={appendChild(node){this.node=node;}};
const note=sandbox.window.ResearchNotes;
const hash='a'.repeat(64);
note.answerAction({mode:'llm',question:'Why use CLIP?',answer:'CLIP works [1].',sources:[{
 citation_index:1,provenance:[{source_id:hash,page_number:2,char_start:3,char_end:9,evidence_text:'works!',parser_id:'text'}]
}]},host);
assert(host.node);
host.node.button.click();
assert.equal(item('research-note-title').value,'Why use CLIP?');
assert.equal(item('research-note-content').value,'CLIP works [1].');
assert(item('research-note-citations').innerHTML.includes('打开原文证据'));
assert(item('research-note-dialog').visible);
const used=sandbox.answerCitationIds({mode:"partial_answer", answer:"一般解释 [9]，论文结论 [2]。",
  statements:[{kind:"general_knowledge",evidence_ids:[9]},{kind:"source_fact",evidence_ids:[2]}]});
assert.deepEqual([...used],[2]);
assert.deepEqual([...sandbox.answerCitationIds({answer:"正文 [2]。\n\nSources\n[1] A\n[2] B"})],[2]);
const emptyHost={appendChild(){throw Error('no evidence answer should not offer save');}};
note.answerAction({mode:'no_evidence',answer:'No sources'},emptyHost);

(async () => {
  const page = {id:9,stable_id:"method:b1",type:"method",title:"CLIP"};
  const missing = {id:null,stable_id:"topic:old",type:"topic",title:"Old topic",available:false};
  const event = dataset => ({target:{closest:()=>({dataset})}});
  let writes=[], changes=0, reject=true;
  sandbox.document.dispatchEvent = ev => {assert.equal(ev.type,"research-notes-changed"); changes++;};
  sandbox.api = async (url, options) => {
    if (options) {
      writes.push(JSON.parse(options.body));
      if (reject) throw Error("save failed");
      return {};
    }
    if (url.startsWith("/api/wiki/pages?")) {
      assert.equal(new URL(url,"http://localhost").searchParams.get("type"),"method");
      return {items:[page],total:1};
    }
    if (url === "/api/research-notes/abc") return {id:"abc",origin:"human",title:"Saved",content:"Text",wiki_pages:[page,missing]};
    return {items:[],total:0};
  };
  note.bind();
  item("note-wiki-type").value="method";
  await item("note-wiki-type").change();
  item("note-wiki-results").click(event({linkPage:page.stable_id}));
  assert.match(item("note-wiki-selected").innerHTML, /target="_blank".*\/#wiki\/method%3Ab1/);
  item("research-note-content").value="My edited draft [1].";
  await item("research-note-form").submit({preventDefault(){}});
  assert.equal(writes[0].citations[0].provenance[0].source_id,hash);
  assert.equal(item("research-note-content").value,"My edited draft [1].");
  assert.deepEqual(writes[0].wiki_page_keys,[page.stable_id]);
  assert.match(item("research-note-error").textContent,/save failed/);
  assert.equal(changes,0);
  reject=false;
  await item("research-note-form").submit({preventDefault(){}});
  assert.equal(changes,1);
  await note.openExisting("abc");
  assert.match(item("note-wiki-selected").innerHTML,/Old topic <small>暂不可用/);
  assert(!item("note-wiki-selected").innerHTML.includes("/#wiki/topic%3Aold"));
  item("note-wiki-selected").click(event({unlinkPage:page.stable_id}));
  item("note-wiki-selected").click(event({unlinkPage:missing.stable_id}));
  await item("research-note-form").submit({preventDefault(){}});
  assert.deepEqual(writes[2].wiki_page_keys,[]);
  await note.openExisting("abc");
  await item("research-note-form").submit({preventDefault(){}});
  assert(!Object.hasOwn(writes[3],"wiki_page_keys"));
  note.answerAction({mode:"partial_answer",research_mode:"deep",question:"Selected?",answer:"A [1]. B [2].",
    statements:[{text:"A",kind:"source_fact",evidence_ids:[1]},{text:"B",kind:"source_fact",evidence_ids:[2]}],
    sources:[{citation_index:1,provenance:[]},{citation_index:2,provenance:[]}]}, host);
  host.node.button.click();
  item("note-excerpt").value="1";
  item("note-excerpt").change();
  assert.equal(item("research-note-content").value,"B [2]");
  item("note-kind").value="literature_fact";
  await item("research-note-form").submit({preventDefault(){}});
  assert.deepEqual(writes[4].citations.map(c=>c.citation_index),[2]);
  assert.equal(writes[4].selected_only,true);
  assert.equal(writes[4].research_mode,"deep");
  assert.equal(writes[4].note_kind,"literature_fact");
})().catch(error => {console.error(error); process.exitCode=1;});
"""
    subprocess.run([node, "-e", harness, str(js)],check=True,timeout=8)
