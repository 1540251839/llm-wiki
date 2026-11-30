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
    classList:{add(){},remove(){}}, insertAdjacentHTML(where, html){this.innerHTML += html;},
    querySelector(name){return {addEventListener:(event, handler)=>{this[name]=handler;}};}});
  return elements.get(selector);
}
const saved = [], state = {askRequestId:0, askSources:new Set()};
const sandbox = {$, state, window:{}, AbortController, TextDecoder, Uint8Array,
  escapeHTML:s=>String(s).replaceAll("&","&amp;").replaceAll("<","&lt;"),
  renderMarkdown:text=>text, renderEvidence(){}, bindCitations(){}, bindWikiLinks(){},
  verificationMarkup:()=>"", askPayload:question=>({question}), saveAnswer:(q,value)=>{saved.push(value); return {question:q};}};
vm.createContext(sandbox);
vm.runInContext(js.slice(js.indexOf("function sufficiencyMarkup("),js.indexOf("function verificationMarkup(")),sandbox);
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
  assert.ok(result.innerHTML.indexOf("模型连接中断") < result.innerHTML.indexOf("本地摘录 [1]"));
  assert.doesNotMatch(result.innerHTML,/未完成的模型回答|internal_detail|<private>/);
  assert.equal(mode.textContent,"本地证据摘录");

  const retry = [["delta",{text:"缺引首稿"}],
    ["reset",{reason:"citation_repair",message:"正在修订正文引用…"}],
    ["status",{stage:"citation_repair",message:"正在核对修订引用"}],
    ["delta",{text:"未核验修订稿"}]];
  async function runRepair(finalEvents) {
    const snapshots = [], rows = [...retry, ...finalEvents];
    let index = 0;
    sandbox.fetch = async()=>({ok:true,body:{getReader:()=>({read:async()=>{
      snapshots.push({phase:phase.innerHTML, text:result.textContent, html:result.innerHTML, saved:saved.length});
      if (index === rows.length) return {done:true};
      const [name,data] = rows[index++];
      return {done:false,value:new TextEncoder().encode("event: "+name+"\ndata: "+JSON.stringify(data)+"\n\n")};
    }})}});
    $("#ask-input").value = "继续提问";
    await sandbox.submitQuestion({preventDefault(){}});
    return snapshots;
  }
  const corrected = {mode:"llm", answer:"有原文依据的结论 [1]。",
    citation_repair:{attempts:1,status:"accepted"}};
  const observed = await runRepair([["result",corrected]]);
  assert.equal(observed[2].text,"正在修订正文引用…");
  assert.match(observed[3].phase,/正在核对修订引用/);
  assert.doesNotMatch(observed[4].html,/未核验修订稿/);
  assert.equal(observed[4].saved,1);
  assert.equal(saved.length,2);
  assert.equal(saved[1].answer,corrected.answer);
  assert.match(phase.innerHTML,/回答已完成 · 引用已修订/);
  assert.doesNotMatch(result.innerHTML,/缺引首稿|未核验修订稿/);
  sandbox.renderAnswer(saved[1],result,mode,true);
  assert.match(phase.innerHTML,/历史记录 · 回答已完成 · 引用已修订/);

  const failed = {...fallback, fallback_reason:"missing_citations", fallback_message:"修订后的陈述仍然缺少引用。",
    citation_repair:{attempts:1,status:"failed"}};
  await runRepair([["reset",{reason:"missing_citations",message:failed.fallback_message}],
                   ["delta",{text:failed.answer}],["result",failed]]);
  assert.equal(saved.length,3);
  assert.equal(saved[2].answer,fallback.answer);
  assert.match(phase.innerHTML,/引用修订未通过 · 已切换为证据摘录/);
  assert.match(result.innerHTML,/修订后的陈述仍然缺少引用/);
  assert.doesNotMatch(result.innerHTML,/缺引首稿|未核验修订稿/);
  await runRepair([]);
  assert.equal(saved.length,3);
  assert.match(result.textContent,/已清除未完成回答/);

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

  sandbox.renderAnswer({mode:"llm",answer:"结论 [1]",sources:[{citation_index:1}],evidence_sufficiency:{
    mode:"rules",semantic_status:"not_requested",counts:{direct_candidate:1},slots:[{label:"方法机制",source_title:"<paper>",
      status:"direct_candidate",citations:[1]}]}},result,mode);
  assert.match(result.innerHTML,/科研证据充分性诊断/);
  assert.match(result.innerHTML,/有直接候选/);
  assert.match(result.innerHTML,/&lt;paper>/);
  assert.match(result.innerHTML,/data-citation="1"/);
  sandbox.renderAnswer({mode:"local_evidence",answer:"历史摘录"},result,mode,true);
  assert.doesNotMatch(result.innerHTML,/科研证据充分性诊断/);

  const original = {question:"谣言检测用了哪些数据集",source_ids:["original-paper"],turn_history:[{question:"Earlier question"}],
    request_options:{evidence_scope:"wiki",evidence_strategy:"A3"},conversation_id:"original-thread",created_at:"old-date"};
  sandbox.renderAnswer(old,result,mode,true,original);
  assert.match(result.innerHTML,/<details[^>]*><summary>查看本轮原文摘录/);
  assert.match(result.innerHTML,/重新回答本题/);
  $("#ask-input").value = "仍待发送的草稿";
  let sent;
  sandbox.fetch=async(url,opts)=>{
    sent=JSON.parse(opts.body);
    return {ok:true,body:new ReadableStream({start(c){
      c.enqueue(new TextEncoder().encode("event: result\ndata: "+JSON.stringify(corrected)+"\n\n"));c.close();
    }})};
  };
  await result["[data-retry-answer]"]({preventDefault(){}});
  assert.deepEqual(sent,{question:original.question,source_ids:["original-paper"],history:original.turn_history,
    conversation_id:"original-thread",answer_policy:"grounded",evidence_scope:"wiki",evidence_strategy:"A3"});
  original.request_options.answer_policy = "augmented";
  await sandbox.submitQuestion({preventDefault(){}},{},original);
  assert.equal(sent.answer_policy,"augmented");
  assert.equal($("#ask-input").value,"仍待发送的草稿");
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
    subprocess.run([node, "-e", script, str(asset)], check=True)
