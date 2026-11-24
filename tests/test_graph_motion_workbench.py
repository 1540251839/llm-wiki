"""Verify the motion controller through the workbench's actual renderer and controls."""

from test_graph_frontend import run_graph_js


MOTION_SETUP = r"""
const clock={time:0, sequence:0, queued:new Map()};
sandbox.window.performance={now:()=>clock.time};
sandbox.window.requestAnimationFrame=fn=>{clock.queued.set(++clock.sequence,fn);return clock.sequence};
sandbox.window.cancelAnimationFrame=id=>clock.queued.delete(id);
const media={matches:false, addEventListener:(event,fn)=>media.change=fn};
sandbox.window.matchMedia=()=>media;
sandbox.document={hidden:false,addEventListener:(event,fn)=>sandbox.document[event]=fn};
const storage=new Map();
sandbox.localStorage={getItem:key=>storage.get(key),setItem:(key,value)=>storage.set(key,value)};
vm.runInContext(fs.readFileSync(require('path').join(require('path').dirname(process.argv[1]),'graph-motion.js'),'utf8'),sandbox);
sandbox.bindGraphMotion();
function step(ms){
  clock.time+=ms;
  const pending=[...clock.queued.values()];clock.queued.clear();
  for(const frame of pending)frame(clock.time);
}
"""


def test_drag_release_draws_transient_geometry_and_persists_only_the_drop(run_graph_js):
    run_graph_js(MOTION_SETUP + r"""
state.libraryId='local-test';
await sandbox.loadGraph('__all__');
assert(clock.queued.size>0);
step(950);
const [paper,neighbor]=nodes;
const rest={...state.graph.positions.get(neighbor.id)};
const paperRest={...state.graph.positions.get(paper.id)};
const glyph=sandbox.$$('[data-graph-node]',element('#graph-canvas')).find(el=>el.dataset.graphNode===paper.id);
const here=screenPoint(paperRest);
const start=pointerEvent(glyph,here.x,here.y);
const dragged={...start,clientX:here.x+45,clientY:here.y+35};
sandbox.graphPointerDown(start);sandbox.graphPointerMove(dragged);step(150);
const offset=sandbox.graphDisplayPositions().get(neighbor.id);
assert(offset.x!==rest.x||offset.y!==rest.y);
const neighborGlyph=sandbox.$$('[data-graph-node]',element('#graph-canvas')).find(el=>el.dataset.graphNode===neighbor.id);
assert.strictEqual(neighborGlyph.getAttribute('transform'),`translate(${offset.x} ${offset.y})`);
assert.strictEqual(state.graph.positions.get(neighbor.id).x,rest.x);
sandbox.graphPointerUp(dragged);step(700);
assert.strictEqual(clock.queued.size,0);
assert.strictEqual(sandbox.graphDisplayPositions().get(neighbor.id).x,rest.x);
assert.strictEqual(state.graph.positions.get(paper.id).x,paperRest.x+45);
const saved=new Map(JSON.parse(storage.get(state.graph.storageKey)).positions);
assert.strictEqual(saved.get(neighbor.id).x,rest.x);
assert.strictEqual(saved.get(paper.id).x,paperRest.x+45);
sandbox.graphHistory();assert.strictEqual(state.graph.positions.get(paper.id).x,paperRest.x);
assert.strictEqual(clock.queued.size,0);
""")


def test_system_reduction_and_manual_preference_apply_during_motion(run_graph_js):
    run_graph_js(MOTION_SETUP + r"""
state.activeView='graph';
await sandbox.loadGraph('__all__');assert(clock.queued.size);
const button=element('#graph-motion-toggle');
media.matches=true;media.change();
assert(button.disabled);assert.strictEqual(button.getAttribute('aria-pressed'),'false');
assert.strictEqual(clock.queued.size,0);
assert.strictEqual(sandbox.graphDisplayPositions(),state.graph.positions);
media.matches=false;media.change();assert(!button.disabled);
button.listeners.click();
assert.strictEqual(storage.get('researchwiki.map.motion'),'fixed');
await sandbox.loadGraph(nodes[0].id,{mode:'paper'});
assert.strictEqual(clock.queued.size,0);
button.listeners.click();
await sandbox.loadGraph('__all__');
assert(clock.queued.size);
sandbox.document.hidden=true;sandbox.document.visibilitychange();
assert.strictEqual(clock.queued.size,0);
sandbox.document.hidden=false;sandbox.document.visibilitychange();
assert.strictEqual(sandbox.graphDisplayPositions(),state.graph.positions);
assert.strictEqual(clock.queued.size,0);
""")
