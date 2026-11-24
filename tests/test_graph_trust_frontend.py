"""Runtime graph-reader regressions; all evidence and requests are synthetic."""

from test_graph_frontend import run_graph_js


def test_supported_evidence_has_solid_edge_and_parser_bound_inspector(run_graph_js):
    run_graph_js(r"""
const verified=verifiedDatasetEdge();
verified.claim_ids.push('claim-second');verified.evidence_items[0].claim_ids=['claim-test','claim-second'];
response={...payload,edges:[edges[0],verified]};await sandbox.loadGraph();
assert.strictEqual(sandbox.graphEdgeTrust(edges[0]),'extracted');
assert.strictEqual(sandbox.graphEdgeTrust(verified),'verified');
const markup=element('#graph-canvas').innerHTML;
assert(markup.includes('graph-edge verified'));
assert(markup.includes('graph-edge extracted'));
sandbox.selectGraphEdge(verified.id);
const detail=element('#graph-detail').innerHTML;
assert(detail.includes('We tested on DemoSet.'));
assert(detail.includes('claim-test、claim-second'));
assert(detail.includes('parser_id=pymupdf-layout'));
assert(detail.includes('parser_version=layout-v1'));
assert(detail.includes('/api/documents/'+'a'.repeat(64)+'/evidence?page=2'));
assert.strictEqual(state.graph.selectedId,'');
assert.strictEqual(state.graph.selectedEdgeId,verified.id);
""")


def test_supported_label_without_claim_or_verified_locator_is_not_a_fact(run_graph_js):
    run_graph_js(r"""
for(const modify of [e=>{e.claim_ids=[];},e=>{e.evidence_items[0].source_hash_verified=false;},
  e=>{delete e.evidence_items[0].source_hash_verified;},e=>{e.evidence_items[0].char_end=0;},
  e=>{e.evidence_items[0].source_id='b'.repeat(64);},e=>{e.evidence_items[0].claim_id='other';}]){
  const edge=verifiedDatasetEdge();modify(edge);assert.strictEqual(sandbox.graphEdgeTrust(edge),'extracted');
}
const edge=verifiedDatasetEdge();edge.semantic='REFERENCES_METHOD';
assert.strictEqual(sandbox.graphEdgeTrust(edge),'extracted','Dataset evidence cannot prove a different relationship');
""")


def test_unverified_edge_inspector_never_invents_an_evidence_quote(run_graph_js):
    run_graph_js(r"""
await sandbox.loadGraph();sandbox.selectGraphEdge(edges[0].id);
assert(element('#graph-detail').innerHTML.includes('尚无可核验来源'));
assert(!element('#graph-detail').innerHTML.includes('/evidence?'));
assert.strictEqual(state.graph.selection.size,0);
assert(element('#graph-canvas').innerHTML.includes('graph-edge-label selected extracted'));
""")


def test_edge_pointer_keyboard_and_filter_reset_do_not_select_background(run_graph_js):
    run_graph_js(r"""
await sandbox.loadGraph();
const hit=sandbox.$$('[data-graph-edge]',element('#graph-canvas')).find(el=>el.dataset.graphEdge===edges[0].id);
const target={closest:selector=>selector==='[data-graph-edge]'?hit:null};
const position=screenPoint(state.graph.positions.get(nodes[0].id));
sandbox.graphPointerDown(pointerEvent(target,position.x,position.y));
sandbox.graphPointerUp(pointerEvent(target,position.x,position.y));
assert.strictEqual(state.graph.selectedEdgeId,edges[0].id);
hit.listeners.keydown({key:'Enter',preventDefault(){},stopPropagation(){}});
assert.strictEqual(state.graph.selectedEdgeId,edges[0].id);
state.graph.visibleTypes.delete('METHOD');sandbox.refreshGraphFilter();
assert.strictEqual(state.graph.selectedEdgeId,'');
assert(!element('#graph-detail').innerHTML.includes('RELATION INSPECTOR'));
""")


def test_default_hides_derived_navigation_without_losing_isolated_papers(run_graph_js):
    run_graph_js(r"""
const isolated={id:'isolated',name:'未分类论文',type:'PAPER'};
const derived={id:'derived',source:nodes[0].id,target:isolated.id,semantic:'RELATED',trust_level:'derived',verification_status:'derived'};
response={...payload,nodes:[...nodes,isolated],edges:[...edges,derived]};await sandbox.loadGraph();
assert(sandbox.visibleResearchGraph().nodes.some(n=>n.id===isolated.id));
assert(!sandbox.visibleResearchGraph().edges.some(e=>e.id===derived.id));
element('#graph-show-derived').checked=true;sandbox.refreshGraphFilter();
assert(sandbox.visibleResearchGraph().edges.some(e=>e.id===derived.id));
assert(element('#graph-canvas').innerHTML.includes('stroke-dasharray="2 5"'));
""")


def test_topic_focus_uses_real_groups_and_preserves_positions_and_unclassified_return(run_graph_js):
    run_graph_js(r"""
const topic={id:'topic',name:'研究主题',type:'TOPIC'},isolated={id:'isolated',name:'独立论文',type:'PAPER'};
response={...payload,nodes:[...nodes,topic,isolated],edges:[...edges,{id:'topic-link',source:nodes[0].id,target:topic.id,semantic:'STUDIES_TOPIC'}],
  topic_groups:[{id:topic.id,topic_id:topic.id,name:topic.name,node_ids:[topic.id,...nodes.map(n=>n.id),'not-loaded'],paper_ids:[nodes[0].id]}],all_nodes:15};
await sandbox.loadGraph();const before=JSON.stringify([...state.graph.positions]);
const raw=JSON.stringify([state.graph.nodes,state.graph.edges]);
sandbox.focusGraphTopic(topic.id);
assert.strictEqual(sandbox.visibleResearchGraph().nodes.length,4);
assert(element('#graph-view-badge').textContent.includes('主题聚焦'));
assert(element('#graph-library-note').innerHTML.includes('当前 4 / 已加载 5 / 全库 15'));
assert(element('#graph-topic-groups').innerHTML.includes('4/5 个对象'));
assert.strictEqual(JSON.stringify([...state.graph.positions]),before);
sandbox.focusGraphTopic('__unclassified__');
assert.strictEqual(sandbox.visibleResearchGraph().nodes.length,1);
sandbox.focusGraphTopic('');
assert.strictEqual(sandbox.visibleResearchGraph().nodes.length,5);
assert.strictEqual(JSON.stringify([state.graph.nodes,state.graph.edges]),raw);
""")


def test_trust_filter_keeps_only_supported_relationships(run_graph_js):
    run_graph_js(r"""
const verified=verifiedDatasetEdge();response={...payload,edges:[edges[0],verified]};await sandbox.loadGraph();
element('#graph-trust-filter').value='verified';sandbox.refreshGraphFilter();
assert.strictEqual(sandbox.visibleResearchGraph().edges.length,1);
assert.strictEqual(sandbox.visibleResearchGraph().edges[0].id,verified.id);
assert.strictEqual(sandbox.visibleResearchGraph().nodes.length,3,'Type visibility is independent from trust filtering');
""")


def test_g6_edge_hit_uses_the_drawn_straight_line_at_high_zoom(run_graph_js):
    run_graph_js(r"""
await sandbox.loadGraph();state.graph.renderer='g6';state.graph.scale=3;
const a=state.graph.positions.get(nodes[0].id),b=state.graph.positions.get(nodes[1].id);
const midpoint={x:(a.x+b.x)/2,y:(a.y+b.y)/2};
const event={target:{closest:()=>null},currentTarget:element('#graph-canvas')};
assert.strictEqual(sandbox.graphEdgeHit(event,midpoint),edges[0].id);
""")


def test_relation_evidence_deduplicates_spans_and_only_lists_its_own_claims(run_graph_js):
    run_graph_js(r"""
const edge=verifiedDatasetEdge();edge.claim_ids.push('second');
edge.evidence_items[0].claim_ids=['claim-test','unrelated'];
edge.evidence_items.push({...edge.evidence_items[0],claim_id:'second',claim_ids:['second','another-unrelated']});
const before=JSON.stringify(edge);
const items=sandbox.graphEvidenceItems(edge);
assert.strictEqual(items.length,1);
assert.deepStrictEqual(Array.from(items[0].claim_ids),['claim-test','second']);
assert.strictEqual(JSON.stringify(edge),before,'Evidence normalization must not change API objects');
response={...payload,edges:[edge]};await sandbox.loadGraph();sandbox.selectGraphEdge(edge.id);
assert(!element('#graph-detail').innerHTML.includes('unrelated'));
assert(element('#graph-detail').innerHTML.includes('claim-test、second'));
""")


def test_subset_fit_and_zoom_limits_account_for_the_cached_world_size(run_graph_js):
    run_graph_js(r"""
await sandbox.loadGraph();
const g=state.graph,before=JSON.stringify([...g.positions]);
g.dimensions.width=20000;g.dimensions.height=12000;
g.dimensions.viewportWidth=920;g.dimensions.viewportHeight=600;
sandbox.graphFit(false);
assert(g.scale>1.8,'Large global world must not cap focused screen zoom at a tiny size');
const fitted=g.scale;sandbox.graphZoom(1.18);
assert(g.scale>=fitted,'Zoom in after focus must not jump back to the old absolute cap');
assert(g.scale<=sandbox.graphScaleBounds().max);
assert.strictEqual(JSON.stringify([...g.positions]),before,'Fit and zoom cannot reset dragged positions');
""")


def test_small_filtered_subset_does_not_inherit_global_compact_labels(run_graph_js):
    run_graph_js(r"""
const extras=Array.from({length:32},(_,i)=>({id:'extra-'+i,name:'Other '+i,type:'METHOD'}));
response={...payload,nodes:[...nodes,...extras]};await sandbox.loadGraph();
assert(state.graph.dimensions.compact);
const before=JSON.stringify([...state.graph.positions]);
state.graph.visibleTypes=new Set(['PAPER']);sandbox.renderGraph();
assert.strictEqual(state.graph.dimensions.compact,false);
assert.strictEqual(JSON.stringify([...state.graph.positions]),before);
""")
