"""Exercise question status, stream resets and historical answers in the workbench."""
from pathlib import Path
import shutil
import subprocess

import pytest


def test_qa_stream_and_history_display_the_actual_answer_mode():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required for QA workbench test")
    asset = Path(__file__).parents[1] / "researchwiki/web/static/app.js"
    script = r"""
const assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");
const js = fs.readFileSync(process.argv[1], "utf8"), elements = new Map();
function $(selector) {
  if (!elements.has(selector)) elements.set(selector, {innerHTML:"", textContent:"", value:"",
    classList:{add(){},remove(){}}, insertAdjacentHTML(where, html){this.innerHTML += html;}});
  return elements.get(selector);
}
const saved = [], state = {askRequestId:0, askSources:new Set()};
const sandbox = {$, state, window:{}, AbortController, TextDecoder, Uint8Array,
  escapeHTML:s=>String(s).replaceAll("&","&amp;").replaceAll("<","&lt;"),
  renderMarkdown:text=>text, renderEvidence(){}, bindCitations(){}, bindWikiLinks(){},
  verificationMarkup:()=>"", askPayload:question=>({question}), saveAnswer:(q,value)=>saved.push(value)};
vm.createContext(sandbox);
vm.runInContext(js.slice(js.indexOf("function answerPresentation("),js.indexOf("function renderEvidence(")),sandbox);
vm.runInContext(js.slice(js.indexOf("async function submitQuestion("),js.indexOf("const graphColors")),sandbox);
const result = $("#ask-result"), mode = $("#ask-mode"), phase = $("#ask-phases");
const fallback = {mode:"local_evidence", answer:"本地摘录 [1]", fallback_reason:"internal_detail",
  fallback_message:"模型连接中断。<private>"};
const events = [["delta",{text:"未完成的模型回答"}],["reset",{}],["delta",{text:fallback.answer}],["result",fallback]];
const stream = events.map(([name,data])=>"event: "+name+"\ndata: "+JSON.stringify(data)+"\n\n").join("");
const bytes = new TextEncoder().encode(stream);
sandbox.fetch = async()=>({ok:true,body:new ReadableStream({start(c){
  c.enqueue(bytes.slice(0,19)); c.enqueue(bytes.slice(19)); c.close();
}})});
(async()=>{
  $("#ask-input").value = "What is the result?";
  await sandbox.submitQuestion({preventDefault(){}});
  assert.equal(saved.length,1);
  assert.match(phase.innerHTML,/已切换为证据摘录/);
  assert.match(result.innerHTML,/模型连接中断。&lt;private>/);
  assert.doesNotMatch(result.innerHTML,/未完成的模型回答|internal_detail|<private>/);
  assert.equal(mode.textContent,"本地证据摘录");

  const old = {...fallback, fallback_message:undefined, fallback_reason:"generation_incomplete_or_invalid_citations"};
  sandbox.renderAnswer(old,result,mode,true);
  assert.match(phase.innerHTML,/历史记录 · 已切换为证据摘录/);
  assert.doesNotMatch(result.innerHTML,/generation_incomplete/);
  sandbox.renderAnswer({mode:"local_evidence",answer:"Local"},result,mode);
  assert.match(phase.innerHTML,/离线摘录/);
  assert.match(result.innerHTML,/系统设置/);
  sandbox.renderAnswer({mode:"llm",provider:"deepseek",model:"model",answer:"结论 [1]"},result,mode);
  assert.equal(mode.textContent,"deepseek · model");
  assert.match(phase.innerHTML,/回答已完成/);
  assert.doesNotMatch(result.innerHTML,/离线|系统设置/);
  sandbox.renderAnswer({mode:"no_evidence",answer:"无足够证据"},result,mode,true);
  assert.match(phase.innerHTML,/历史记录 · 没有足够证据/);
  sandbox.renderAnswer({mode:"clarification",answer:"请说明方法名称"},result,mode);
  assert.match(phase.innerHTML,/请补充问题/);
  assert.equal(mode.textContent,"问题澄清");
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
    subprocess.run([node, "-e", script, str(asset)], check=True)
