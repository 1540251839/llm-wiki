"""Exercise the method explorer with scoped, ambiguous and unverified data."""
import pytest

from researchwiki.graph.navigation import GraphScopeError
from test_graph_frontend import run_graph_js
from test_graph_reading_navigation import edge, node, read


def test_method_and_paper_pickers_precede_local_depth_and_respect_year():
    nodes = [node("A", "PAPER", 2024), node("B", "PAPER", 2024), node("C", "PAPER", 2017),
             node("X", "METHOD"), node("Y", "METHOD"), node("Z", "METHOD")]
    nodes[3].update(method_category="model", method_category_status="suggested")
    edges = [edge(p, "REFERENCES_METHOD", m) for p, m in zip("ABC", "XYZ")]
    view = read(nodes, edges, center="__method__", year_min=2020, limit=1,
                papers_by_source={"source-A": "A", "source-C": "C"})
    assert view["center"] == "X" and view["visible_nodes"] == 1
    assert [(m["id"], m["method_category"]) for m in view["method_catalog"]] == [("X", "model"), ("Y", None)]
    assert {p["source_id"] for p in view["paper_catalog"] if p["in_scope"]} == {"source-A", None}
    empty = read(nodes[:3], [], center="__method__")
    assert empty["nodes"] == [] and empty["center"] == "" and empty["method_catalog"] == []


def test_global_filter_finds_non_representative_methods_before_overview_and_limit():
    nodes = [node("A", "PAPER", 2024), node("B", "PAPER", 2011)]
    nodes += [node(f"M{i:02}", "METHOD") for i in range(40)]
    nodes[-1].update(method_category="algorithm", method_category_status="suggested")
    edges = [edge("A", "REFERENCES_METHOD", n["id"]) for n in nodes[2:]]
    result = read(nodes, edges, method_category="algorithm", overview=True, limit=1)
    assert [n["id"] for n in result["nodes"]] == ["M39"] and result["scope_nodes"] == 2
    assert len(result["method_catalog"]) == 40
    assert read(nodes, edges, center="__method__", method_category="algorithm")["center"] == "M39"
    assert read(nodes, edges, center="__method__", method_category="conflict")["center"] == ""
    with pytest.raises(GraphScopeError):
        read(nodes, edges, method_category="invented")


def test_method_view_distinguishes_direction_and_evidence_before_assigning_roles(run_graph_js):
    run_graph_js(r"""
const center=nodes[1],base={id:'base',type:'METHOD',name:'Base'},variant={id:'variant',type:'METHOD',name:'Variant'},
  pending={id:'pending',type:'METHOD',name:'Unconfirmed'};
const link=(source,semantic,target)=>({...verifiedDatasetEdge(),id:source+semantic+target,source,target,semantic,label:semantic});
const basis=link(center.id,'BASED_ON',base.id),child=link(variant.id,'VARIANT_OF',center.id);
const uncertain={...link(center.id,'HAS_COMPONENT',pending.id),relation_origin:'wiki_link'};
const graphNodes=[center,base,variant,pending];
response={...payload,center:center.id,nodes:graphNodes,edges:[basis,child,uncertain],method_catalog:graphNodes};
await sandbox.loadGraph(center.id,{mode:'method'});
const roles=state.graph.positions;
assert.equal(roles.get(base.id).methodGroup,'基础架构与理论');
assert.equal(roles.get(variant.id).methodGroup,'此方法的变体');
assert.equal(roles.get(pending.id).methodGroup,'待核验关联');
assert.equal(sandbox.graphMethodRole({...basis,semantic:'COMBINES_METHOD'},base.id),'采用此技术的组合');
assert(!element('#graph-method-panel').classList.contains('hidden'));
assert(element('#graph-method-directions').innerHTML.includes('基础架构与理论'));
assert(element('#graph-detail').innerHTML.includes('← VARIANT_OF'));
assert(!element('#graph-detail').innerHTML.includes('class="graph-role-heading">组成机制'));
assertSvgObjects(graphNodes,response.edges);
""")


def test_method_category_filters_distinguish_absent_metadata_from_conflicting_sources(run_graph_js):
    run_graph_js(r"""
const legacy=nodes[1],clash={id:'clash',type:'METHOD',name:'Same method',method_category_status:'conflict',method_category:'other',
  method_category_sources:[{paper_title:'<A>',categories:['model']},{paper_title:'B',categories:['architecture']}]};
const model={id:'model',type:'METHOD',name:'A model',method_category_status:'suggested',method_category:'model'};
response={...payload,nodes:[...nodes,clash,model]};
await sandbox.loadGraph('__all__',{mode:'global',methodCategory:'unclassified'});
assert.deepEqual(Array.from(sandbox.visibleResearchGraph().nodes.filter(n=>n.type==='METHOD'),n=>n.id),[legacy.id]);
assert.equal(sandbox.graphMethodCategory(legacy),'unclassified');
const html=sandbox.graphMethodCategoryMarkup(clash);
for(const word of ['类别待确认','&lt;A&gt;','具体模型','模型架构'])assert(html.includes(word));
response={...payload,center:clash.id,nodes:[clash],method_catalog:[clash]};
await sandbox.loadGraph(clash.id,{mode:'method',methodCategory:'algorithm'});
assert.equal(state.graph.center,'');
assert(!state.graph.nodes.length);
assert(element('#graph-empty-status').innerHTML.includes('当前范围没有可探索的方法'));
""")


def test_scoped_method_reader_opens_notes_and_hands_only_eligible_papers_to_qa_and_compare(run_graph_js):
    run_graph_js(r"""
const sids=['a','b','c'].map(letter=>letter.repeat(64));
const center={...nodes[1],page_id:4};
const papers=sids.map((source_id,i)=>({id:'p'+i,name:'P'+i,source_id,type:'PAPER',in_scope:i!==2,year:i===2?2014:2024}));
const url='/api/documents/'+sids[0]+'/evidence?page=1&start=3&end=93&parser_id=pdf';
const wiki={id:4,type:'method',stable_id:'method:4',sources:sids.map((source_id,i)=>({source_id,paper_title:'Study '+i})),
  content:'<!-- pending-reading:start -->\n## 所属论文与应用场景\n  - 关键机制（待核验）：机制一 · [原文第 1 页]('+url+')\n<!-- pending-reading:end -->'};
const original=sandbox.api,actions=new Map();
sandbox.api=async path=>path==='/api/wiki/pages/4'?wiki:original(path);
sandbox.document={createElement:()=>({})};sandbox.paperEvidenceHref=path=>path;
element('#graph-detail').querySelector=()=>({append:b=>actions.set(b.textContent,b)});
element('#graph-node-notes').querySelector=()=>({});
let linkedPage=null,asked=null,compared=null;
sandbox.bindRelatedNotes=(el,page)=>{linkedPage=page.id;};
sandbox.askFromKnowledge=page=>{asked=page.sources.map(row=>row.source_id);};
response={...payload,center:center.id,nodes:[center,papers[0]],edges:[],method_catalog:[center],paper_catalog:papers};
await sandbox.loadGraph(center.id,{mode:'method',yearMin:2020});
assert.equal(linkedPage,4);
assert(element('#graph-reading-preview').innerHTML.includes('关键机制'));
assert(element('#graph-reading-preview').innerHTML.includes('待核验解读'));
actions.get('围绕此节点提问').onclick();
assert.deepEqual(Array.from(asked),sids.slice(0,2));
sandbox.loadGraph=(center,opts)=>{compared=opts;};
actions.get('比较相关论文').onclick();
assert.deepEqual(Array.from(compared.papers),['p0','p1']);
assert.equal(compared.yearMin,2020);
""")
