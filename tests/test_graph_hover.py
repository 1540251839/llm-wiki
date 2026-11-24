"""Transient graph focus and finite G6 opacity transitions."""

from test_graph_frontend import run_graph_js


def test_svg_pointer_and_keyboard_preview_only_one_visible_hop(run_graph_js):
    run_graph_js(r"""
await sandbox.loadGraph();
sandbox.bindGraphPreview();
const g=state.graph,svg=element('#graph-canvas');
const [paper,method,dataset]=sandbox.$$('[data-graph-node]',svg);
const detail=element('#graph-detail').innerHTML,layout=sandbox.graphSnapshot();
svg.listeners.pointerover({pointerType:'mouse',target:method});
assert.strictEqual(g.hoverId,nodes[1].id);
assert(method.classList.contains('peek-center'));
assert(paper.classList.contains('peek-caption'));
assert(dataset.classList.contains('peek-muted'), 'A two-hop object must stay outside hover focus');
const line=sandbox.$$('[data-graph-edge]',svg).find(el=>el.dataset.graphEdge===edges[0].id);
assert(line.classList.contains('peek-edge'));
assert.strictEqual(g.selection.size,0);
assert.strictEqual(element('#graph-detail').innerHTML,detail);
assert.deepStrictEqual(sandbox.graphSnapshot(),layout);
svg.listeners.focusin({target:dataset});
svg.listeners.pointerout({relatedTarget:null,pointerType:'mouse'});
assert.strictEqual(g.hoverId,nodes[2].id,'Keyboard reading survives a pointer exit');
svg.listeners.focusout({relatedTarget:null});
assert(!g.hoverId&&!method.classList.contains('peek-muted'));
svg.listeners.pointerover({pointerType:'touch',target:method});
assert(!g.hoverId,'Touch navigation should not leave a sticky hover');
sandbox.graphSelect([nodes[2].id]);
svg.listeners.pointerover({pointerType:'mouse',target:method});
svg.listeners.pointerout({relatedTarget:null,pointerType:'mouse'});
assert.strictEqual(g.selectedId,nodes[2].id);
assert(g.selection.has(nodes[2].id));
""")


def test_g6_focus_transitions_end_and_restore_previous_opacity(run_graph_js):
    run_graph_js(r"""
const painted=new Map(),handlers={};
const update=items=>items.forEach(el=>painted.set(el.id,{...painted.get(el.id),...el.style}));
class FixtureGraph {
  constructor(options){update(options.data.nodes);update(options.data.edges);}
  on(name,fn){handlers[name]=fn;}
  render(){return Promise.resolve();}
  updateNodeData(items){update(items);}
  updateEdgeData(items){update(items);}
  draw(){} destroy(){}
}
sandbox.window.G6={Graph:FixtureGraph};
state.graph.renderer='g6';
await sandbox.loadGraph();
await new Promise(resolve=>setImmediate(resolve));
let now=0,seq=0,frames=new Map();
sandbox.window.performance={now:()=>now};
sandbox.window.requestAnimationFrame=fn=>{frames.set(++seq,fn);return seq;};
sandbox.window.cancelAnimationFrame=id=>frames.delete(id);
const tick=t=>{now=t;const pending=[...frames.values()];frames.clear();pending.forEach(fn=>fn(t));};
const id=nodes[2].id,baseline=painted.get(id).opacity;
handlers['node:pointerenter']({target:{id:nodes[1].id},pointerType:'mouse'});
assert.strictEqual(frames.size,1);
tick(90);
const midpoint=painted.get(id).opacity;
assert(midpoint<baseline && midpoint>.17);
handlers['node:pointerleave']();
assert.strictEqual(frames.size,1);
tick(270);
assert.strictEqual(painted.get(id).opacity,baseline);
assert.strictEqual(frames.size,0,'Fade must release its last frame');
state.graph.motionMedia={matches:true};
handlers['node:pointerenter']({target:{id:nodes[1].id}});
assert.strictEqual(frames.size,0,'Respect reduced motion immediately');
assert.strictEqual(painted.get(id).opacity,.17);
assert.strictEqual(painted.get(nodes[0].id).labelOpacity,1);
assert.strictEqual(painted.get(edges[0].id).opacity,1);
assert(painted.get(edges[1].id).opacity<=.06);
""")
