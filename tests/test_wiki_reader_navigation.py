"""Exercise selection and evidence links in the shipped Wiki reader."""
import shutil
import subprocess
from pathlib import Path

import pytest


def test_method_reader_selection_and_async_navigation():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for frontend behavior tests")
    script = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");
const asset = fs.readFileSync(process.argv[1], "utf8");
function element(dataset = {}) {
  return {dataset, value:"", listeners:{}, classList:{toggle(){}, add(){}, remove(){}},
    addEventListener(event, fn){ this.listeners[event] = fn; }, setAttribute(){}, focus(){}, scrollIntoView(){}};
}
const list = element(), detail = element(), search = element(), filter = element();
const panels = {"#wiki-list":list, "#wiki-detail":detail, "#wiki-search":search,
  "#wiki-type-filter":filter, "#wiki-count":element()};
let buttons = [], pages, fetchDetail;
Object.defineProperty(list, "innerHTML", {set(v) {
  buttons = [...v.matchAll(/data-page-id="(\d+)" data-page-title="([^"]+)"/g)]
    .map(m => element({pageId:m[1], pageTitle:m[2]}));
}});
const citation = element({wikiCitation:1}), card = element(), evidencePanel = {open:false};
card.closest = () => evidencePanel;
card.scrollIntoView = () => assert.equal(evidencePanel.open, true);
const method = (id, title) => ({id, title, type:"method", path:"wiki/methods/sample.md", content:title});
const one = method(1, "BERT"), two = method(2, "Bi-GCN");
const state = {wiki:{listRequest:0,detailRequest:0,selectedId:"",linkedSearch:false}};
const urls = [];
const sandbox = {state, window:{}, escapeHTML:v=>String(v??""), wikiQuestions:{},
  sourceFileURL:()=>"", wikiSourceCount:()=>0, evidenceMarkup:()=>"", renderWikiReading:s=>s,
  bindWikiLinks(){}, $:s=>panels[s] || (s === "#wiki-source-1" ? card : null),
  $$:s=>s === "[data-page-id]" || s === ".wiki-item" ? buttons : s === "[data-wiki-citation]" ? [citation] : [],
  api:async url=>{
    urls.push(url);
    if (url.includes("?")) return pages(new URL(url, "http://localhost").searchParams);
    return fetchDetail(Number(url.split("/").pop()));
  },
};
vm.createContext(sandbox);
vm.runInContext(asset.slice(asset.indexOf("const wikiTypeLabels"),asset.indexOf("const entityTypeLabels")), sandbox);
vm.runInContext(asset.slice(asset.indexOf("async function openWikiPage("),asset.indexOf("function openUpload(")), sandbox);
sandbox.showView = (_name,target) => sandbox.loadWiki(target);
const rows = items => ({items, total:items.length});
(async()=>{
  pages = () => rows([one,two]); fetchDetail = id => id===1 ? one : two;
  await sandbox.setWikiType("method");
  assert.match(detail.innerHTML, /<h2>BERT<\/h2>/);
  assert.equal(state.wiki.selectedId, "1");
  citation.listeners.click();
  assert.equal(evidencePanel.open, true);
  await buttons[1].listeners.click();
  await sandbox.loadWiki();
  assert.match(detail.innerHTML, /<h2>Bi-GCN<\/h2>/);

  urls.length = 0;
  await sandbox.goToWikiPage(2, "Bi-GCN");
  assert.equal(urls.length, 2);  // One directory fetch and one detail fetch.
  assert.equal(search.value, "Bi-GCN");
  await sandbox.setWikiType("method");
  assert.equal(search.value, "");
  search.value = "BERT";
  pages = params => rows(params.get("q")==="BERT" ? [one] : []);
  await sandbox.setWikiType("method");
  assert.equal(search.value, "BERT");
  assert.match(detail.innerHTML, /<h2>BERT<\/h2>/);
  pages = () => rows([]);
  await sandbox.setWikiType("topic");
  assert.match(detail.innerHTML, /没有匹配/);
  assert.equal(state.wiki.selectedId, "");

  let resolveList;
  pages = () => new Promise(resolve => {resolveList=resolve;});
  const slowList = sandbox.setWikiType("topic");
  pages = () => rows([one,two]);
  await sandbox.setWikiType("method");
  resolveList(rows([])); await slowList;
  assert.match(detail.innerHTML, /<h2>BERT<\/h2>/);
  let resolveDetail;
  fetchDetail = id=>id===1 ? new Promise(resolve => {resolveDetail=resolve;}) : two;
  const slowPage = buttons[0].listeners.click();
  await buttons[1].listeners.click();
  resolveDetail(one); await slowPage;
  assert.match(detail.innerHTML, /<h2>Bi-GCN<\/h2>/);

  pages = () => rows([one,{...one, id:3, type:"topic"}]);
  await sandbox.goToWikiTitle("BERT");
  assert.match(detail.innerHTML, /请选择/);

  const linked = {...two, stable_id:"method:1772f8f160814b12"};
  pages = params => params.has("stable_id") ? rows([linked]) : {items:[one], total:2};
  fetchDetail = () => linked;
  await sandbox.loadWiki({stableId:linked.stable_id});
  assert.match(detail.innerHTML, /<h2>Bi-GCN<\/h2>/);
  assert.equal(buttons[0].dataset.pageTitle, "BERT"); // Preserve the directory around a deep link.
  fetchDetail = () => ({...one, id:linked.id, stable_id:"method:0000000000000000"});
  await sandbox.loadWiki({stableId:linked.stable_id});
  assert.match(detail.textContent, /知识页已变更/);
  pages = () => rows([one]);
  await sandbox.loadWiki({stableId:linked.stable_id});
  assert.match(detail.textContent, /知识页已不可用/);

  let finishLookup, lookupStarted;
  const lookup = new Promise(resolve => {lookupStarted=resolve;});
  pages = params => params.has("stable_id") ? new Promise(resolve => {
    finishLookup = resolve; lookupStarted();
  }) : {items:[one], total:2};
  fetchDetail = id => id === one.id ? one : linked;
  const slowLink = sandbox.loadWiki({stableId:linked.stable_id});
  await lookup;
  await buttons[0].listeners.click();
  finishLookup(rows([linked])); await slowLink;
  assert.equal(state.wiki.selectedId, String(one.id));
})().catch(error=>{console.error(error); process.exitCode=1});
"""
    asset = Path(__file__).parents[1] / "researchwiki/web/static/app.js"
    subprocess.run([node, "-e", script, str(asset)], check=True)


def test_concise_reader_keeps_claim_numbers_notes_and_exhaustive_mode():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for frontend behavior tests")
    script = r"""
const assert = require("node:assert/strict");
const asset = require("node:fs").readFileSync(process.argv[1], "utf8");
const source = asset.slice(asset.indexOf("function renderWikiReading("), asset.indexOf("function sourceFileURL("));
const render = new Function("renderMarkdown", "escapeHTML", source + ";return renderWikiReading")(s=>s, s=>s);
const doc = "## 核心方法\nmethod\n## 已核验事实\nfact [9]\n## 我的笔记\nmy note\n## 来源证据\npage 3";
for (const mode of ["focused","standard","exhaustive"]) {
  const html = render(doc,"paper",mode);
  assert.match(html, /<h3>核心方法<\/h3>/);
  assert.match(html, mode === "exhaustive" ? /<h3>已核验事实/ : /<summary>已核验事实/);
  for (const text of ["fact [9]","my note","page 3"]) assert.ok(html.includes(text));
}
assert.match(render("## 相关论文\npaper", "topic"), /<h3>相关论文/);
"""
    path = Path(__file__).resolve().parents[1] / "researchwiki/web/static/app.js"
    subprocess.run([node, "-e", script, str(path)], check=True)


def test_anchored_knowledge_notes_only_link_to_valid_local_evidence_routes():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for frontend behavior tests")
    script = r"""
const assert = require("node:assert/strict");
const asset = require("node:fs").readFileSync(process.argv[1], "utf8");
const src = asset.slice(asset.indexOf("function paperEvidenceHref("), asset.indexOf("function renderMarkdown("));
const render = new Function("escapeHTML", src + ";return inlineMarkdown")(s=>s.replaceAll("&","&amp;"));
const base = "/api/documents/" + "a".repeat(64) + "/evidence?page=4&start=12&end=32";
const md = url => "[原文第 4 页](" + url + ")";
const href = '/#wiki/paper%3A' + 'a'.repeat(64) + '?page=4&amp;start=12&amp;end=32&amp;parser_id=pymupdf&amp;parser_version=1.24';
assert.ok(render(md(base + "&parser_id=pymupdf&parser_version=1.24")).includes('href="' + href + '"'));
for (const path of ["/api/settings", base+"&redirect=external", base.replace("/evidence","/private"), "//host" + base]) {
  assert.ok(!render(md(path)).includes("<a "));
}
const route = asset.slice(asset.indexOf("function showView("), asset.indexOf("async function loadHealth("));
const node = {classList:{toggle(){}}, value:""};
const state = {activeView:"wiki",wiki:{}};
let hash="";
const show = new Function("state", "$", "$$", "document", "history", "syncWikiType", "loadWiki",
  route + ";return showView")(state,()=>node,()=>[],{getElementById:()=>node},
    {replaceState:(_s,_t,url)=>{hash=url;}},()=>{},target=>target);
const path = href.replaceAll("&amp;","&").slice(2);
const target = show(path);
assert.equal(state.wiki.paperMode,"compare");
assert.equal(hash,"#"+path);
assert.equal(target.evidence.char_start,12);
assert.equal(target.evidence.char_end,32);
assert.equal(target.evidence.page_number,4);
assert.equal(target.evidence.evidence_url,base+"&parser_id=pymupdf&parser_version=1.24");
assert.equal(show(path.replace("end=32","end=5")).evidence,undefined);
"""
    path = Path(__file__).resolve().parents[1] / "researchwiki/web/static/app.js"
    subprocess.run([node, "-e", script, str(path)], check=True)
