"""Exercise the community, comparison and neighbourhood readers without model calls."""

from test_graph_frontend import run_graph_js


def test_community_draws_region_without_new_nodes_and_requests_full_scope(run_graph_js):
    run_graph_js(r"""
const peer={id:'second',type:'PAPER',name:'第二篇论文',year:2023,page_id:4};
const group={id:'community:A',name:'共享方法',paper_ids:[nodes[0].id,peer.id],
  node_ids:[...nodes.map(n=>n.id),peer.id],paper_count:2,node_count:4,representative_entities:[nodes[1]]};
response={...payload,nodes:[...nodes,peer],communities:[group],paper_catalog:[nodes[0],peer],all_nodes:900,scope_nodes:900};
await sandbox.loadGraph();
const regions=element('#graph-community-regions').innerHTML;
assert(regions.includes('class="graph-region-haze"')&&regions.includes('class="graph-region-island"'));
assert(!regions.includes('<polygon')&&regions.includes('class="graph-region-caption"'));
assert(/class="graph-region-island" d="M [^"]+ C [^"]+ Z"/.test(regions));
assert(regions.includes('>共享方法<title>'));
state.graph.scale=.3;
const visible=sandbox.graphVisualLabels(state.graph.nodes,state.graph.edges,element('#graph-canvas'));
assert(visible.labels.get(nodes[0].id).show&&visible.labels.get(nodes[1].id).show);
assert(element('#graph-community-list').innerHTML.includes('共享方法'));
assert(element('#graph-community-count').textContent.includes('1 个社区'));
assertSvgObjects(response.nodes,edges);
await sandbox.loadGraph('__all__',{community:group.id,mode:'global',yearMin:'2023'});
assert(requests.some(url=>url.includes('community=community%3AA')&&url.includes('year_min=2023')));
assert(element('#graph-view-badge').textContent.includes('社区聚焦'));
await sandbox.focusGraphTopic('unloaded');
assert(requests.some(url=>url.includes('topic=unloaded')&&!url.includes('community=')));
""")


def test_two_hops_and_recommendations_display_actual_shared_knowledge(run_graph_js):
    run_graph_js(r"""
const peer={id:'b',type:'PAPER',name:'相关论文',year:2020,page_id:4};
response={...payload,paper_catalog:[nodes[0],peer],related_papers:[{paper_id:'b',name:'相关论文',shared_entities:[nodes[1]]}]};
await sandbox.loadGraph(nodes[0].id,{mode:'paper',depth:2});
assert(requests.some(url=>url.includes('depth=2')));
assert(element('#graph-view-badge').textContent.includes('两跳'));
assert(element('#graph-related-papers').innerHTML.includes('证据约束方法'));
assert(element('#graph-community-regions').innerHTML==='');
""")


def test_comparison_selects_full_catalog_and_distinguishes_shared_from_unique(run_graph_js):
    run_graph_js(r"""
const a=nodes[0],b={id:'b',name:'远端论文',year:2020},c={id:'c',name:'<第三篇>'};
response={...payload,paper_catalog:[a,b,c]};
await sandbox.loadGraph('__all__',{mode:'compare',papers:[a.id]});
assert(element('#graph-comparison').innerHTML.includes('至少两篇'));
assert(element('#view-graph .graph-layout').classList.contains('hidden'));
response={...response,comparison:{paper_ids:[a.id,b.id,c.id],
  shared:[{...nodes[2],page_id:55,paper_ids:[a.id,b.id,c.id]}],
  partial:[{id:'part',name:'部分共有',type:'TOPIC',paper_ids:[a.id,b.id]}],
  unique:{b:[{id:'u',name:'独特主题',type:'TOPIC'}]}}};
await sandbox.loadGraph('__all__',{mode:'compare',papers:[a.id,b.id,c.id]});
assert(requests.some(url=>url.includes('papers='+encodeURIComponent([a.id,b.id,c.id].join(',')))&&url.includes('compare=true')));
const result=element('#graph-comparison').innerHTML;
for(const term of ['全部共有','部分论文共有','独特主题','&lt;第三篇&gt;','data-map-wiki="55"'])assert(result.includes(term));
assert(!element('#view-graph .graph-layout').classList.contains('hidden'));
""")


def test_mobile_comparison_opens_the_paper_picker_and_desktop_restores_navigation(run_graph_js):
    run_graph_js(r"""
const nav=element('#graph-navigation'), compareButton=element('#compare-tab');
const breakpoint={matches:true,addEventListener:(name,fn)=>{breakpoint.resize=fn;}};
const selectAll=sandbox.$$;
compareButton.dataset={mapMode:'compare'};
sandbox.$$=(selector,root)=>selector==='[data-map-mode]'?[compareButton]:selectAll(selector,root);
sandbox.window.matchMedia=()=>breakpoint;
await sandbox.loadGraph();
sandbox.bindGraphMapControls();
assert.strictEqual(nav.open,false);
compareButton.listeners.click();
assert.strictEqual(nav.open,true);
nav.open=false;
breakpoint.matches=false;
breakpoint.resize();
assert.strictEqual(nav.open,true);
""")


def test_verified_roles_and_bibliographic_citations_require_their_own_evidence(run_graph_js):
    run_graph_js(r"""
const method=verifiedDatasetEdge();method.semantic='PROPOSES_METHOD';
assert.strictEqual(sandbox.graphEdgeTrust(method),'verified');
method.relation_origin='wiki_link';
assert.strictEqual(sandbox.graphEdgeTrust(method),'extracted');
const cite=verifiedDatasetEdge();cite.semantic='CITES_PAPER';cite.relation_origin='reference_match';
cite.citation_basis='exact_title';cite.claim_ids=[];const span=cite.evidence_items[0];
delete span.claim_id;span.citation_basis='exact_title';
assert.strictEqual(sandbox.graphEdgeTrust(cite),'verified');
assert(!sandbox.graphEvidenceMarkup(sandbox.graphEvidenceItems(cite)[0]).includes('Claim：'));
delete span.parser_version;
assert.strictEqual(sandbox.graphEdgeTrust(cite),'extracted');
""")


def test_reader_uses_bounded_generated_excerpt_and_located_source(run_graph_js):
    run_graph_js(r"""
const source={verification_status:'supported',claim_id:'claim:1',evidence_text:'Original <text>',
  page_number:2,char_start:3,char_end:18,citation_index:4,evidence_url:'/api/documents/test/evidence?page=2'};
const page={type:'paper',content:'## 基本信息\n作者：<Author>\n年份：2021\n<!-- pending-reading:start -->\n## 中文摘要\nA <draft>.\n<!-- pending-reading:end -->\n## 我的笔记\nPrivate note',sources:[source]};
const preview=sandbox.graphWikiPreview(page);
for(const value of ['&lt;Author&gt;','&lt;draft&gt;','待核验解读','Original &lt;text&gt;','[4] 第 2 页'])assert(preview.includes(value));
assert(!preview.includes('Private note'));
source.verification_status='pending_review';
assert(!sandbox.graphWikiPreview(page).includes('原文摘录'));
""")


def test_matrix_cells_follow_actual_owners_and_navigation_loads_scope(run_graph_js):
    run_graph_js(r"""
const papers=['one','two','three'];
const html=sandbox.graphComparisonMarkup({paper_ids:papers,partial:[{type:'METHOD',name:'Example',paper_ids:['one','three']}]},new Map());
const firstRow=html.split('<tbody>')[1].split('</tr>')[0];
assert(firstRow.includes('Example'));
assert.deepStrictEqual(Array.from(firstRow.matchAll(/<td[^>]*>(.*?)<\/td>/g),m=>m[1]),['●','—','●']);
assert(sandbox.graphMapRequest('__all__',{mode:'global'}).includes('limit=120'));
assert(sandbox.graphMapRequest('__all__',{mode:'global',community:'c'}).includes('limit=400'));
""")


def test_semantic_zoom_uses_screen_scale_and_preserves_search_and_selection(run_graph_js):
    run_graph_js(r"""
const extras=Array.from({length:24},(_,i)=>({id:'entity'+i,type:'METHOD',name:'短名'+i}));
response={...payload,nodes:[...nodes,...extras]};
await sandbox.loadGraph();
const g=state.graph,host=element('#graph-canvas');
const factor=()=>sandbox.graphViewport(host).factor*g.scale;
for(const [i,n] of response.nodes.entries()){
  const p=g.positions.get(n.id);p.x=100+(i%5)*180;p.y=90+Math.floor(i/5)*125;
}
host.getBoundingClientRect=()=>({left:0,top:0,width:g.dimensions.width*.4,height:g.dimensions.height*.4});
g.scale=1;assert.strictEqual(factor(),.4);
const labels=()=>sandbox.graphVisualLabels(g.nodes,g.edges,host);
assert.strictEqual(labels().level,'overview');
assert(!labels().labels.get(extras[20].id).show);
g.selection.add(extras[20].id);
assert(labels().labels.get(extras[20].id).show);
element('#graph-search').value=extras[23].name;
assert(labels().labels.get(extras[23].id).show);
g.scale=2;assert.strictEqual(labels().level,'community');
g.scale=4;assert.strictEqual(labels().level,'detail');
assert(labels().labels.get(extras[10].id).show);
const coarse=sandbox.graphG6Data(g.nodes,g.edges);
assert.strictEqual(coarse.nodes.find(n=>n.id===extras[10].id).type,'diamond');
""")


def test_parallel_and_reverse_edges_have_stable_individually_selectable_lanes(run_graph_js):
    run_graph_js(r"""
const links=[edges[0],{...edges[0],id:'second'},{...edges[0],id:'reverse',source:edges[0].target,target:edges[0].source}];
response={...payload,edges:links};await sandbox.loadGraph();
const g=state.graph,lanes=sandbox.graphEdgeLanes(links);
assert.deepStrictEqual([...lanes],[...sandbox.graphEdgeLanes([...links].reverse())]);
const paths=new Set();
g.renderer='g6';g.scale=2;
const event={target:{closest:()=>null},currentTarget:element('#graph-g6')};
const rich=sandbox.graphG6Data(g.nodes,links);
for(const e of links){
  const curve=sandbox.graphEdgeGeometry(g.positions.get(e.source),g.positions.get(e.target),lanes.get(e.id));
  const mid={x:curve.x,y:curve.y+6};
  assert.strictEqual(sandbox.graphEdgeHit(event,mid),e.id);
  const svgHit={target:{closest:()=>({dataset:{graphEdge:links[0].id}})},currentTarget:element('#graph-canvas')};
  g.renderer='svg';assert.strictEqual(sandbox.graphEdgeHit(svgHit,mid),e.id);g.renderer='g6';
  paths.add(Math.round(mid.x)+'/'+Math.round(mid.y));
  const model=rich.edges.find(item=>item.id===e.id),control=sandbox.graphPixelPoint(curve.c,event.currentTarget);
  assert.strictEqual(model.type,'quadratic');
  assert.deepStrictEqual(Array.from(model.style.controlPoint),[control.x,control.y]);
}
assert.strictEqual(paths.size,3);
""")


def test_reader_overview_only_previews_a_current_evidence_backed_edge(run_graph_js):
    run_graph_js(r"""
const edge=verifiedDatasetEdge();response={...payload,edges:[edges[0],edge]};
await sandbox.loadGraph();
assert(element('#graph-detail').innerHTML.includes('We tested on DemoSet.'));
assert(element('#graph-detail').innerHTML.includes('parser_version=layout-v1'));
element('#graph-trust-filter').value='extracted';
sandbox.refreshGraphFilter();
assert(!element('#graph-detail').innerHTML.includes('We tested on DemoSet.'));
""")


def test_soft_island_path_is_deterministic_and_closed(run_graph_js):
    run_graph_js(r"""
const corners=[[10,10],[170,10],[170,100],[10,100]];
const path=sandbox.graphCommunityIslandPath(corners);
assert(path.startsWith('M 10 10 C ') && path.endsWith(' Z'));
assert.strictEqual(path,sandbox.graphCommunityIslandPath(corners));
assert.strictEqual((path.match(/C /g)||[]).length,4);
assert(!/NaN|Infinity|undefined/.test(path));
assert.strictEqual(sandbox.graphCommunityIslandPath([]),'');
""")
