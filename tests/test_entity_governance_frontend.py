"""Run the shipped offline entity-review UI with stubbed APIs, never user data."""

import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).parents[1]
ASSET = ROOT / "researchwiki/web/static/app.js"

HARNESS = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const source = fs.readFileSync(process.argv[1], 'utf8');
const start = source.indexOf('const entityTypeLabels =');
const end = source.indexOf('function inlineMarkdown(', start);
assert(start >= 0 && end > start);
const elements = new Map();
function element(selector) {
  if (!elements.has(selector)) {
    const classes = new Set();
    const item = {innerHTML:'', textContent:'', value:'', checked:false, disabled:false, dataset:{}, listeners:{},
      classList:{toggle(name, value){value ? classes.add(name) : classes.delete(name);}, contains:name => classes.has(name)},
      addEventListener(name, callback){this.listeners[name] = callback;},
      scrollIntoView(){}, focus(){}};
    elements.set(selector, item);
  }
  return elements.get(selector);
}
const left = {canonical_id:'method:gcg', type:'method', name:'GCG', aliases:['Greedy Coordinate Gradient'],
  sources:['paper-one'], claims_count:2, supported_claims_count:1, wiki_page_id:'page-one'};
const right = {canonical_id:'method:gcg-attack', type:'method', name:'GCG attack', aliases:[],
  sources:['paper-two'], claims_count:3, supported_claims_count:0, wiki_page_id:'page-two'};
const candidate = {pair_id:'pair-one', type:'method', left, right, score:.91,
  fingerprint:'fingerprint-1', reasons:[{code:'name', message:'简称与用途写法相近'}], warnings:['核对方法变体']};
const governance = {revision:'revision-1', candidates:{items:[candidate],total:1},
  groups:[left, right], history:[{id:'operation-1', action:'merge', at:'2026-10-13T02:00:00Z',
    label:'GCG attack → GCG', can_undo:true}]};
const detail = {revision:'revision-1', candidate,
  left_evidence:[{kind:'supported', source_id:'paper-one', source_hash_verified:true, page:2,
    char_start:10, char_end:50, text:'Supported statement'}],
  right_evidence:[{kind:'raw_excerpt', source_id:'paper-two', source_hash_verified:true, page:3,
    char_start:15, char_end:55, text:'Raw excerpt is not a supported statement'}]};
const preview = {preview_token:'preview-1', revision:'revision-1', left,right,target:left,
  impact:{pages_before:2,pages_after:1,source_count:2,claim_count:5,notes_count:0},warnings:['需要核对版本']};
const requests = [], toasts = [], opens = [];
const state = {entities:{revision:null, requestId:0, detailRequestId:0, busy:false, selected:null, preview:null,data:null}};
let override = null, confirm = true, overviewLoads = 0;
const sandbox = {state, $:element, $$:()=>[],
  escapeHTML:value => String(value ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;')
    .replaceAll('>','&gt;').replaceAll('"','&quot;').replaceAll("'",'&#039;'),
  formatDate:value=>value || '—', toast:message=>toasts.push(message),
  window:{confirm:()=>confirm}, goToWikiPage:id=>opens.push(id),
  loadOverview:async()=>{overviewLoads += 1;},
  api:async(path,options={})=>{
    requests.push({path,options});
    if (override) return override(path,options);
    if (path.startsWith('/api/entities/governance?')) return governance;
    if (path.startsWith('/api/entities/candidates/')) return detail;
    if (path === '/api/entities/preview') return preview;
    if (path === '/api/entities/aliases/preview') return {...preview,action:'alias',alias:'New Alias'};
    return {ok:true};
  },
};
vm.createContext(sandbox);
vm.runInContext(source.slice(start,end),sandbox);
const event = {preventDefault(){}};
"""


def run_js(body: str) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for frontend behavior tests")
    result = subprocess.run(
        [node, "-e", HARNESS + "\n(async()=>{\n" + body + "\n})().catch(e=>{console.error(e);process.exitCode=1});", str(ASSET)],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_candidates_require_review_and_do_not_mutate_on_load():
    run_js(r"""
await sandbox.loadEntityGovernance();
assert.equal(requests.length,1);
assert(requests[0].path.startsWith('/api/entities/governance?'));
assert.equal(state.entities.revision,'revision-1');
assert(element('#entity-candidate-list').innerHTML.includes('相似度 91% · 仅匹配线索'));
assert(element('#entity-candidate-list').innerHTML.includes('核对方法变体'));
assert(element('#entity-group-list').innerHTML.includes('Greedy Coordinate Gradient'));
assert(element('#entity-operation-history').innerHTML.includes('data-entity-undo="operation-1"'));
assert(element('#entity-governance-status').textContent.includes('当前范围没有自动合并记录'));
""")


def test_automatic_merges_display_proof_and_one_click_split_sends_revision():
    run_js(r"""
const row = {type:"dataset",from_id:"dataset:left",to_id:"dataset:right",
  from_name:"MHC",to_name:"Multilingual HateCheck",reason:"原文明确给出别名 <example>",
  evidence:[{source_id:"a".repeat(64),source_title:"Example",page_number:8,char_start:12,char_end:37}]};
governance.auto_merges=[row];
await sandbox.loadEntityGovernance();
assert.equal(requests.length, 1);
const markup = element('#entity-auto-list').innerHTML;
assert(markup.includes('MHC → Multilingual HateCheck'));
assert(markup.includes('&lt;example&gt;'));
assert(markup.includes('/#wiki/paper%3A'+'a'.repeat(64)+'?page=8&start=12&end=37'));
assert(markup.includes('恢复独立'));
assert(element('#entity-governance-status').textContent.includes('已自动合并 1 组'));
override = path => {
  if (path === '/api/entities/separate-automatic') {governance.auto_merges=[]; return {ok:true};}
  return governance;
};
await sandbox.separateAutomaticEntities(row);
const split = requests.find(item=>item.path === '/api/entities/separate-automatic');
assert.equal(split.options.method,'POST');
assert.deepEqual(JSON.parse(split.options.body),{from_id:'dataset:left',to_id:'dataset:right',revision:'revision-1'});
assert.equal(overviewLoads,1);
assert(element('#entity-governance-status').textContent.includes('已恢复独立'));
await sandbox.separateAutomaticEntities(row);
assert.equal(requests.filter(item=>item.path === '/api/entities/separate-automatic').length, 1);
""")


def test_markup_escapes_candidate_alias_reason_and_evidence():
    run_js(r"""
const evil = '<img src=x onerror=alert(1)>';
sandbox.renderEntityCandidates({candidates:{items:[{...candidate,left:{...left,name:evil},
  reasons:[{message:evil}],warnings:[evil]}]}});
assert(!element('#entity-candidate-list').innerHTML.includes(evil));
assert(element('#entity-candidate-list').innerHTML.includes('&lt;img'));
sandbox.renderEntityGroups([{...left,aliases:[evil]}]);
assert(!element('#entity-group-list').innerHTML.includes(evil));
const markup = sandbox.entityEvidenceMarkup([{kind:'raw_excerpt',source_id:'a',
  source_hash_verified:true,page:1,char_start:1,char_end:2,text:evil}]);
assert(!markup.includes(evil));
assert(markup.includes('原文摘录 · 不等于已支持'));
""")


def test_verified_locator_links_and_raw_supported_distinction():
    run_js(r"""
const raw = sandbox.entityEvidenceMarkup(detail.right_evidence);
assert(raw.includes('原文摘录 · 不等于已支持'));
assert(raw.includes('/api/documents/paper-two/evidence?page=3&start=15&end=55'));
assert(raw.includes('#page=3'));
const supported = sandbox.entityEvidenceMarkup(detail.left_evidence);
assert(supported.includes('已支持论断'));
const custom = sandbox.entityEvidenceMarkup([{...detail.left_evidence[0],parser_id:'layout-engine',parser_version:'v1 & verified'}]);
assert(custom.includes('&parser_id=layout-engine&parser_version=v1%20%26%20verified'));
const invalid = sandbox.entityEvidenceMarkup([{...detail.left_evidence[0],source_hash_verified:false}]);
assert(invalid.includes('来源哈希未核验'));
assert(!invalid.includes('href='));
assert(sandbox.entityEvidenceMarkup([]).includes('不要仅凭名称'));
""")


def test_preview_then_explicit_confirmation_is_required():
    run_js(r"""
await sandbox.loadEntityGovernance();
await sandbox.openEntityCandidate('pair-one');
element('input[name="entity-target"]:checked').value='method:gcg';
element('#entity-decision-reason').value='已核对原文定义';
await sandbox.previewEntityMerge(event);
const post = requests.find(item=>item.path === '/api/entities/preview');
assert.deepEqual(JSON.parse(post.options.body),{left_id:'method:gcg',right_id:'method:gcg-attack',
  target_id:'method:gcg',revision:'revision-1',fingerprint:'fingerprint-1',reason:'已核对原文定义'});
assert(element('#entity-preview-panel').innerHTML.includes('费用 0'));
assert(element('#entity-preview-panel').innerHTML.includes('2 → 1'));
assert(element('#entity-confirm-merge').disabled);
await sandbox.commitEntityPreview();
assert(!requests.some(item=>item.path === '/api/entities/merge'));
element('#entity-confirm-check').checked=true;
element('#entity-confirm-reason').value='人工核对';
await sandbox.commitEntityPreview();
const merge = requests.find(item=>item.path === '/api/entities/merge');
assert.deepEqual(JSON.parse(merge.options.body),{preview_token:'preview-1',reason:'人工核对',confirm:true});
assert.equal(state.entities.preview,null);
assert.equal(overviewLoads,1);
""")


def test_duplicate_submission_is_blocked_while_preview_is_pending():
    run_js(r"""
state.entities.selected=candidate; state.entities.revision='revision-1';
element('input[name="entity-target"]:checked').value='method:gcg';
let resolvePreview;
override=()=>new Promise(resolve=>{resolvePreview=resolve;});
const first = sandbox.previewEntityMerge(event);
assert(state.entities.busy);
await sandbox.previewEntityMerge(event);
assert.equal(requests.length,1);
resolvePreview(preview); await first;
assert(!state.entities.busy);
""")


def test_stale_preview_clears_token_and_reloads_before_more_actions():
    run_js(r"""
state.entities.selected=candidate; state.entities.revision='revision-1';
state.entities.preview=preview;
element('input[name="entity-target"]:checked').value='method:gcg';
override=(path)=>{
  if(path==='/api/entities/preview'){const error=new Error('changed');error.status=409;throw error;}
  return governance;
};
await sandbox.previewEntityMerge(event);
assert.equal(state.entities.preview,null);
assert.equal(state.entities.selected,null);
assert(requests.some(item=>item.path.startsWith('/api/entities/governance?')));
assert(element('#entity-governance-status').textContent.includes('旧预览已失效'));
assert(!state.entities.busy);
""")


def test_cancel_reject_does_not_mutate_and_confirm_saves_fingerprint():
    run_js(r"""
state.entities.selected=candidate;state.entities.revision='revision-1';
sandbox.window.confirm=()=>{throw new Error('Entity governance must not use native dialogs');};
await sandbox.rejectEntityCandidate();
assert.equal(requests.length,0);
assert(element('#entity-preview-panel').innerHTML.includes('role="alertdialog"'));
assert(element('#entity-preview-panel').innerHTML.includes('不删除、合并或改写任何知识页'));
element('#entity-cancel-reject').listeners.click();
assert.equal(state.entities.pendingReject,null);
await sandbox.commitEntityRejection();assert.equal(requests.length,0);
element('#entity-decision-reason').value='范围不相同';
await sandbox.rejectEntityCandidate();
element('#entity-confirm-reject-reason').value='范围不相同';
await element('#entity-confirm-reject').listeners.click();
const reject=requests.find(item=>item.path==='/api/entities/reject');
assert.deepEqual(JSON.parse(reject.options.body),{pair_id:'pair-one',revision:'revision-1',
  fingerprint:'fingerprint-1',reason:'范围不相同'});
assert(element('#entity-governance-status').textContent.includes('不会再提示'));
assert(!source.slice(start,end).includes('window.confirm'));
""")


def test_inline_reject_blocks_duplicates_and_stale_confirmations():
    run_js(r"""
state.entities.selected=candidate;state.entities.revision='revision-1';
await sandbox.rejectEntityCandidate();
let resolveReject;
override=path=>path==='/api/entities/reject' ? new Promise(resolve=>{resolveReject=resolve;}) : governance;
const first=sandbox.commitEntityRejection();
assert(state.entities.busy);
await sandbox.commitEntityRejection();
assert.equal(requests.filter(item=>item.path==='/api/entities/reject').length,1);
resolveReject({ok:true});await first;
assert(!state.entities.busy);
state.entities.selected=candidate;
await sandbox.rejectEntityCandidate();
state.entities.revision='revision-2';
await sandbox.commitEntityRejection();
assert.equal(requests.filter(item=>item.path==='/api/entities/reject').length,1);
assert(element('#entity-governance-status').textContent.includes('确认已失效'));
""")


def test_alias_registration_requires_the_same_preview_confirm_flow():
    run_js(r"""
state.entities.revision='revision-1';
element('[name="alias"]').value='New Alias';
await sandbox.previewEntityAlias(event,{dataset:{entityAliasForm:'method:gcg'}});
const post=requests.find(item=>item.path==='/api/entities/aliases/preview');
assert.deepEqual(JSON.parse(post.options.body),{canonical_id:'method:gcg',alias:'New Alias',revision:'revision-1'});
assert(element('#entity-preview-panel').innerHTML.includes('确认登记别名'));
assert(element('#entity-preview-panel').innerHTML.includes('New Alias'));
assert(!requests.some(item=>item.path==='/api/entities/merge'));
""")


def test_undo_respects_backend_eligibility_and_confirmation():
    run_js(r"""
state.entities.data=governance;state.entities.revision='revision-1';
sandbox.window.confirm=()=>{throw new Error('Native dialogs must not be used for undo');};
await sandbox.confirmEntityUndo('missing');assert.equal(requests.length,0);
await sandbox.confirmEntityUndo('operation-1');assert.equal(requests.length,0);
assert(element('#entity-undo-confirmation').innerHTML.includes('role="alertdialog"'));
assert(element('#entity-undo-confirmation').innerHTML.includes('不删除新导入的资料'));
assert(element('#entity-undo-confirmation').innerHTML.includes('确认撤销'));
element('#entity-cancel-undo').listeners.click();
assert.equal(state.entities.pendingUndo,null);
await sandbox.commitEntityUndo();assert.equal(requests.length,0);
await sandbox.confirmEntityUndo('operation-1');
await element('#entity-confirm-undo').listeners.click();
const undo=requests.find(item=>item.path==='/api/entities/undo');
assert.deepEqual(JSON.parse(undo.options.body),{operation_id:'operation-1',revision:'revision-1',confirm:true});
assert(element('#entity-governance-status').textContent.includes('已回滚'));
assert.equal(state.entities.pendingUndo,null);
""")


def test_inline_undo_blocks_duplicate_posts_and_respects_reviewed_revision():
    run_js(r"""
state.entities.data=governance;state.entities.revision='revision-1';
await sandbox.confirmEntityUndo('operation-1');
let resolveUndo;
override=path=>path==='/api/entities/undo' ? new Promise(resolve=>{resolveUndo=resolve;}) : governance;
const first=sandbox.commitEntityUndo();
assert(state.entities.busy);
await sandbox.commitEntityUndo();
assert.equal(requests.filter(item=>item.path==='/api/entities/undo').length,1);
resolveUndo({ok:true});await first;
assert(!state.entities.busy);
await sandbox.confirmEntityUndo('operation-1');
state.entities.revision='revision-2';
await sandbox.commitEntityUndo();
assert.equal(requests.filter(item=>item.path==='/api/entities/undo').length,1);
assert(element('#entity-governance-status').textContent.includes('撤销确认已失效'));
""")


def test_inline_undo_409_clears_confirmation_and_refreshes_records():
    run_js(r"""
state.entities.data=governance;state.entities.revision='revision-1';
await sandbox.confirmEntityUndo('operation-1');
override=path=>{
  if(path==='/api/entities/undo'){const error=new Error('identity changed');error.status=409;throw error;}
  return governance;
};
await sandbox.commitEntityUndo();
assert.equal(state.entities.pendingUndo,null);
assert.equal(element('#entity-undo-confirmation').innerHTML,'');
assert(requests.some(item=>item.path.startsWith('/api/entities/governance?')));
assert(element('#entity-governance-status').textContent.includes('旧预览已失效'));
""")


def test_old_governance_response_cannot_replace_newer_filters():
    run_js(r"""
let resolvers=[];override=()=>new Promise(resolve=>resolvers.push(resolve));
const first=sandbox.loadEntityGovernance();
element('#entity-search').value='new';
const second=sandbox.loadEntityGovernance();
resolvers[1]({...governance,revision:'new-revision'});await second;
resolvers[0]({...governance,revision:'old-revision'});await first;
assert.equal(state.entities.revision,'new-revision');
assert(requests[1].path.includes('q=new'));
""")


def test_governance_remains_secondary_to_six_main_navigation_entries():
    html = (ROOT / "researchwiki/web/static/index.html").read_text()
    # The existing research notes workspace now has its own navigation entry.
    # Entity governance must remain a secondary action, not a main destination.
    assert html.count('class="nav-item') == 6
    assert 'class="nav-item" data-view="notes"' in html
    assert 'data-view="entities"' not in html
    assert 'id="view-entities"' in html
    assert html.count('data-jump="entities"') >= 2
    assert 'id="entity-filter-form"' in html
    assert 'role="status" aria-live="polite"' in html


def test_only_entity_mutations_receive_local_action_header_and_errors_keep_status():
    run_js(r"""
const received=[];
sandbox.Headers=Headers;
sandbox.fetch=async(path,options)=>{
  received.push({path,options});
  return {ok:true,status:200,headers:new Headers({'content-type':'application/json'}),json:async()=>({ok:true})};
};
vm.runInContext(source.slice(source.indexOf('async function api('),source.indexOf('function toast(')),sandbox);
await sandbox.api('/api/entities/governance');
assert(!received[0].options.headers);
await sandbox.api('/api/entities/merge',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
assert.equal(received[1].options.headers.get('X-RW-Config-Action'),'1');
assert.equal(received[1].options.headers.get('Content-Type'),'application/json');
await sandbox.api('/api/documents/x/retry',{method:'POST'});
assert(!received[2].options.headers);
sandbox.fetch=async()=>({ok:false,status:409,headers:new Headers({'content-type':'application/json'}),
  json:async()=>({detail:'stale reviewed snapshot'})});
let error;try{await sandbox.api('/api/entities/merge',{method:'POST'});}catch(value){error=value;}
assert.equal(error.status,409);
assert.equal(error.message,'stale reviewed snapshot');
""")
