"""Regression checks for the research conversation sidebar."""
from pathlib import Path
import shutil
import subprocess

import pytest


def test_research_history_grouping_search_and_selection():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required for research history test")
    asset = Path(__file__).parents[1] / "researchwiki/web/static/app.js"
    script = r"""
const assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");
const source = fs.readFileSync(process.argv[1], "utf8");
const list = {innerHTML:"", scrollTop:0, querySelectorAll(){return [];}};
const search = {value:""};
const now = new Date();
function date(offset) { const d = new Date(now); d.setDate(d.getDate()+offset); return d.toISOString(); }
const turn = (id, question, offset, title) => ({conversation_id:id, question, created_at:date(offset), conversation_title:title, result:{sources:[]}});
const state = {askConversation:"a", askAnchor:"", askHistory:[
  turn("a","Follow up",0,"Stable title"),
  turn("b","Yesterday",-1),
  turn("a","Initial question",-2),
  turn("c","Older",-12)
]};
const sandbox = {state, $:s=>s==="#ask-history-list"?list:search, $$:()=>[],
  escapeHTML:s=>String(s).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;"),
  formatDate:s=>s};
vm.createContext(sandbox);
vm.runInContext(source.slice(source.indexOf("function persistAskHistory("), source.indexOf("function syncLibraryIdentity(")), sandbox);
sandbox.renderAskHistory();
assert.match(list.innerHTML,/今天/);
assert.match(list.innerHTML,/昨天/);
assert.match(list.innerHTML,/更早/);
assert.match(list.innerHTML,/Stable title/);
assert.match(list.innerHTML,/ask-thread-card is-active/);
assert.match(list.innerHTML,/查看 2 轮提问/);
assert.match(list.innerHTML,/data-history-index="0"/);
search.value="initial question";
sandbox.renderAskHistory();
assert.match(list.innerHTML,/Stable title/);
assert.doesNotMatch(list.innerHTML,/Older/);
search.value="not found";
sandbox.renderAskHistory();
assert.match(list.innerHTML,/没有匹配/);
assert.equal(sandbox.askHistoryGroup(date(-4),now),"最近 7 天");
assert.equal(sandbox.askHistoryGroup("invalid",now),"更早");
"""
    subprocess.run([node, "-e", script, str(asset)], check=True)
