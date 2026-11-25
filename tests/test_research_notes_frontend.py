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
const emptyHost={appendChild(){throw Error('no evidence answer should not offer save');}};
note.answerAction({mode:'no_evidence',answer:'No sources'},emptyHost);
"""
    subprocess.run([node, "-e", harness, str(js)],check=True,timeout=8)
