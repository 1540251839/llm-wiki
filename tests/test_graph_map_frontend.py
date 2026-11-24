"""Exercise the community, comparison and neighbourhood readers without model calls."""

from test_graph_frontend import run_graph_js


def test_community_draws_region_without_new_nodes_and_requests_full_scope(run_graph_js):
    run_graph_js(r"""
const peer={id:'second',type:'PAPER',name:'第二篇论文',year:2023,page_id:4};
const group={id:'community:A',name:'共享方法',paper_ids:[nodes[0].id,peer.id],
  node_ids:[...nodes.map(n=>n.id),peer.id],paper_count:2,node_count:4,representative_entities:[nodes[1]]};
response={...payload,nodes:[...nodes,peer],communities:[group],paper_catalog:[nodes[0],peer],all_nodes:900,scope_nodes:900};
await sandbox.loadGraph();
assert(element('#graph-community-regions').innerHTML.includes('<polygon'));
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
