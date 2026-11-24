"""Exercise finite graph motion with a controlled animation clock."""
from pathlib import Path
import shutil
import subprocess

import pytest


ASSET = Path(__file__).parents[1] / "researchwiki/web/static/graph-motion.js"
HARNESS = r"""
const assert = require('node:assert/strict'), fs = require('node:fs'), vm = require('node:vm');
let now = 32, handle = 0, draws = 0, reduced = false;
const pending = new Map();
const window = {
  performance: {now: () => now},
  matchMedia: () => ({matches: reduced}),
  requestAnimationFrame: fn => {pending.set(++handle, fn); assert(pending.size <= 1); return handle;},
  cancelAnimationFrame: key => pending.delete(key),
};
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), {window});
function tick(ms) {
  now += ms;
  const frames = [...pending.values()];
  pending.clear();
  for (const fn of frames) fn(now);
}
function controller() {return window.ResearchMapMotion.create({onFrame: () => draws++});}
function point(id, x, y) {return [id, {id, x, y, r: 9}];}
const p = new Map([point('a', 50, 50), point('b', 130, 50), point('c', 220, 150),
                   point('locked', 130, 135), point('hidden', 52, 80), point('lonely', 800, 800)]);
const ab = {source: 'a', target: 'b'}, ba = {source:'b',target:'a'};
const config = {positions:p, key:'scope', edges:[ab, {source:'a',target:'locked'},
    {source:'a',target:'hidden'},{source:'a',target:'lonely',trust_level:'derived'}],
  pinned:new Set(['locked']), visibleIds:new Set(['a','b','c','locked','lonely'])};
"""


@pytest.fixture
def motion_js():
    node = shutil.which("node")
    if not node:
        pytest.skip("Graph motion tests require Node.js")

    def run(code):
        subprocess.run([node, "-e", HARNESS + code, str(ASSET)], check=True, timeout=8)
    return run


def test_entry_only_moves_displayed_unpinned_points_and_sleeps(motion_js):
    motion_js(r"""
const m=controller(), before=JSON.stringify([...p]);
m.scene(config);
const start=m.positions().get('a').x;
assert.notEqual(start,p.get('a').x);
assert.equal(m.positions().get('locked'),p.get('locked'));
assert.equal(m.positions().get('hidden'),p.get('hidden'));
tick(160);
assert(Math.abs(m.positions().get('a').x-50)<Math.abs(start-50));
m.scene({...config}); // Repaint the same view; do not restart its clock.
tick(760);
assert.equal(m.positions(),p);
assert.equal(pending.size,0);
const after=draws;
tick(5000);assert.equal(draws,after);
assert.equal(JSON.stringify([...p]),before);
""")


def test_drag_only_moves_neighbors_and_nearby_objects_and_recovers(motion_js):
    motion_js(r"""
const m=controller(), selection=new Set(['a']), before=JSON.stringify([...p]);
m.scene({...config,animate:false});
const held=m.beginDrag(selection);
assert.equal(held.get('a').x,50);
p.get('a').y+=38;
m.drag(selection,0,38);
tick(180);
const shown=m.positions();
assert(shown.get('b').y>50);
for(const id of ['a','c','hidden','locked','lonely'])assert.equal(shown.get(id),p.get(id));
const curve = m.bend(ab,shown.get('a'),shown.get('b'));
assert(Math.abs(curve)>1 && Math.abs(curve)<=16);
assert.equal(m.bend(ba,shown.get('b'),shown.get('a')), -curve);
tick(750);
assert.equal(pending.size,0); // No animation while pointer is held still.
m.release();
tick(180);assert(Math.abs(m.bend(ab,p.get('a'),p.get('b')))<Math.abs(curve));
tick(600);assert.equal(pending.size,0);assert.equal(m.positions(),p);
assert.equal(m.bend(ab,p.get('a'),p.get('b')),0);
assert.equal(p.get('a').y,88);
p.get('a').y-=38;
assert.equal(JSON.stringify([...p]),before);
""")


def test_collisions_multiselect_and_updated_visible_edges(motion_js):
    motion_js(r"""
const m=controller();
m.scene({...config,animate:false});
const selected=new Set(['a','b','locked']);
m.beginDrag(selected);
p.get('a').x=220;p.get('a').y=150; // Drag onto a nearby, unlinked visible object.
m.drag(selected,170,100);tick(190);
assert(m.positions().get('c').x>p.get('c').x);
for(const id of ['a','b','locked'])assert.equal(m.positions().get(id),p.get(id));
assert.equal(m.bend(ab,p.get('a'),p.get('b')),0);
m.release();tick(900);
const one=new Set(['a']);
m.scene({...config,animate:false,edges:[{source:'a',target:'lonely'}]});
m.beginDrag(one);p.get('a').y+=70;
m.drag(one,0,70);tick(180);
assert(m.positions().get('lonely').y>p.get('lonely').y);
assert.equal(m.positions().get('b'),p.get('b'));
m.cancel();assert.equal(m.positions(),p);assert.equal(pending.size,0);
""")


def test_static_preference_interruption_and_manual_coordinate_handoff(motion_js):
    motion_js(r"""
reduced=true;
const m=controller();
m.scene(config);assert.equal(m.positions(),p);assert.equal(pending.size,0);
m.beginDrag(new Set(['a']));m.drag(new Set(['a']),10,10);m.release();
assert.equal(pending.size,0);
m.setEnabled(true);
const next=new Map([...p].map(([id,n])=>[id,{...n,x:n.x+40}]));
m.scene({...config,key:'community',positions:next});
tick(100);
const prior=m.positions().get('a').x, other=m.positions().get('b').y;
const grab=m.beginDrag(new Set(['a']));
assert.equal(grab.get('a').x,prior);
assert.equal(m.positions().get('b').y,other);
next.get('a').x=prior+12;
m.drag(new Set(['a']),12,0);
assert.equal(m.positions().get('a'),next.get('a'));
m.setEnabled(false);
assert.equal(m.positions(),next);assert.equal(pending.size,0);
m.scene({...config,key:'restored'});assert.equal(m.positions(),p);assert.equal(pending.size,0);
""")
