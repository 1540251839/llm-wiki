"""Execute the actual graph UI functions without a browser or external services."""

import shutil
import subprocess
from pathlib import Path

import pytest


ASSET = Path(__file__).parents[1] / "researchwiki/web/static/app.js"

HARNESS = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const source = fs.readFileSync(process.argv[1], 'utf8');
const evidenceURLHelper = source.slice(source.indexOf('function paperEvidenceHref('), source.indexOf('function inlineMarkdown('));
const start = source.indexOf('const graphColors =');
const end = source.indexOf('async function searchOriginalSource(', start);
assert(start >= 0 && end > start, 'Graph function block must exist');
const elements = new Map();
function element(key) {
  if (!elements.has(key)) {
    const classes = new Set(key === '#graph-g6' ? ['hidden'] : []);
    const el = {
      innerHTML: '', textContent: '', value: '', clientWidth: 920, style: {},
      attributes: {}, listeners: {}, disabled: false, capturedPointers: new Set(),
      classList: {
        add: (...values) => values.forEach(value => classes.add(value)),
        remove: (...values) => values.forEach(value => classes.delete(value)),
        contains: value => classes.has(value),
        toggle(value, force) {
          const enabled = force === undefined ? !classes.has(value) : force;
          enabled ? classes.add(value) : classes.delete(value);
          return enabled;
        },
      },
      setAttribute: (name, value) => { el.attributes[name] = String(value); },
      getAttribute: name => el.attributes[name],
      addEventListener: (name, callback) => { el.listeners[name] = callback; },
      closest: () => element('#stage-body'),
      getBoundingClientRect: () => ({left: 10, top: 20,
        width: state.graph.dimensions?.width || el.clientWidth,
        height: state.graph.dimensions?.height || 600}),
      setPointerCapture: id => el.capturedPointers.add(id),
      hasPointerCapture: id => el.capturedPointers.has(id),
      releasePointerCapture: id => el.capturedPointers.delete(id),
    };
    elements.set(key, el);
  }
  return elements.get(key);
}
const nodes = [
  {id: 'research:paper', name: 'A真实论文', type: 'PAPER'},
  {id: 'research:method', name: '证据约束方法', type: 'METHOD'},
  {id: 'research:dataset', name: '真实数据集', type: 'DATASET'},
];
const edges = [
  {id: 'edge:method', source: nodes[0].id, target: nodes[1].id,
   semantic: 'REFERENCES_METHOD', label: '关联方法'},
  {id: 'edge:dataset', source: nodes[0].id, target: nodes[2].id,
   semantic: 'MENTIONS_DATASET', label: '提及数据集'},
];
const payload = {
  nodes, edges, center: nodes[0].id,
  stats: {nodes: nodes.length, edges: edges.length},
  node_types: {PAPER: 1, METHOD: 1, DATASET: 1},
};
const overview = {documents: 5, page_types: {paper: 4}, statuses: {INDEXED: 4, FAILED: 1}};
function verifiedDatasetEdge() {
  const sourceId='a'.repeat(64),quote='We tested on DemoSet.';
  return {id:'edge:verified-dataset',source:nodes[0].id,target:nodes[2].id,semantic:'TESTED_ON',label:'已核验测试用途',
    trust_level:'verified',verification_status:'supported',relation_origin:'verified_claim',source_id:sourceId,
    claim_ids:['claim-test'],evidence_items:[{claim_id:'claim-test',source_id:sourceId,page_number:2,
      char_start:10,char_end:10+quote.length,evidence_text:quote,source_hash_verified:true,parser_id:'pymupdf-layout',parser_version:'layout-v1'}]};
}
const requests = [], toasts = [];
const state = {graph: {
  nodes: [], edges: [], visibleTypes: new Set(), scale: 1, panX: 0, panY: 0,
  center: '', renderer: 'svg', g6: null,
}};
let response = payload;
const sandbox = {
  state, window: {setTimeout, clearTimeout},
  $: element, $$: (selector, root) => {
    if (!root) return [];
    if (selector === '[data-graph-paper]') {
      return [...root.innerHTML.matchAll(/data-graph-paper="([^"]+)"/g)].map(match => {
        const button = element('paper-button:' + match[1]);
        button.dataset = {graphPaper: match[1]};
        return button;
      });
    }
    if (selector === '[data-graph-node]') {
      return [...root.innerHTML.matchAll(/<g\b[^>]*data-graph-node="([^"]+)"[^>]*>/g)].map(match => {
        const node = element('svg-node:' + match[1]);
        node.dataset = {graphNode: match[1]};
        node.tagName = 'g'; node.closest = () => node;
        return node;
      });
    }
    if (selector === '[data-graph-edge]') {
      return [...root.innerHTML.matchAll(/<(path|g)\b[^>]*data-graph-edge="([^"]+)"[^>]*>/g)].map(match => {
        const edge = element('svg-edge:' + match[1] + ':' + match[2]);
        edge.dataset = {graphEdge: match[2], source: match[0].match(/data-source="([^"]+)"/)?.[1],
          target: match[0].match(/data-target="([^"]+)"/)?.[1]};
        edge.tagName = match[1];
        return edge;
      });
    }
    return [];
  },
  escapeHTML: value => String(value ?? '').replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;').replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;').replaceAll("'", '&#039;'),
  renderMetric: (icon, value, label) => `<span>${icon}:${value}:${label}</span>`,
  toast: message => toasts.push(message),
  evidenceMarkup: () => '', goToWikiPage: () => {},
  api: async path => {
    requests.push(path);
    if (path === '/api/overview') return overview;
    if (path.startsWith('/api/wiki/pages/')) return {sources: []};
    if (response instanceof Error) throw response;
    return response;
  },
};
vm.createContext(sandbox);
vm.runInContext(evidenceURLHelper + source.slice(start, end), sandbox);
function assertSvgObjects(expectedNodes, expectedEdges) {
  const markup = element('#graph-canvas').innerHTML;
  assert.strictEqual((markup.match(/data-graph-node=/g) || []).length, expectedNodes.length);
  assert.strictEqual((markup.match(/<path class="graph-edge /g) || []).length, expectedEdges.length);
  for (const node of expectedNodes) assert(markup.includes(`data-graph-node="${node.id}"`));
  assert(!/NaN|Infinity|undefined/.test(markup));
  assert(!element('#graph-canvas').classList.contains('hidden'));
  assert(element('#graph-g6').classList.contains('hidden'));
}
function pointerEvent(target, x, y, pointerId = 7) {
  return {currentTarget: element('#graph-canvas'), target, clientX: x, clientY: y,
    pointerId, button: 0, buttons: 1, pointerType: 'mouse',
    preventDefault() {}, stopPropagation() {}};
}
function screenPoint(position) {
  const {width, height} = state.graph.dimensions;
  const bounds = element('#graph-canvas').getBoundingClientRect();
  return {x: bounds.left + state.graph.panX + width / 2 + (position.x - width / 2) * state.graph.scale,
    y: bounds.top + state.graph.panY + height / 2 + (position.y - height / 2) * state.graph.scale};
}
"""


@pytest.fixture
def run_graph_js():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is unavailable for graph frontend runtime regressions")

    def run(scenario):
        script = HARNESS + "\n(async () => {\n" + scenario + "\n})().catch(error => { console.error(error); process.exitCode = 1; });"
        completed = subprocess.run(
            [node, "-e", script, str(ASSET)], capture_output=True, text=True, timeout=15
        )
        assert completed.returncode == 0, completed.stdout + completed.stderr

    return run


def test_local_load_renders_without_an_undefined_graph_global(run_graph_js):
    run_graph_js(r"""
assert(!Object.hasOwn(sandbox, 'graph'));
await sandbox.loadGraph('');
const graphRequests = requests.filter(path => path.startsWith('/api/graph/research?'));
assert.strictEqual(graphRequests.length, 1);
assert(graphRequests[0].startsWith('/api/graph/research?center=&'));
assert.strictEqual(state.graph.center, nodes[0].id);
assert.strictEqual(state.graph.selectedId, nodes[0].id);
assertSvgObjects(nodes, edges);
assert(element('#graph-view-badge').textContent.includes('局部'));
assert(element('#graph-detail').innerHTML.includes('A真实论文'));
assert(element('#graph-empty-status').classList.contains('hidden'));
""")


def test_default_load_shows_all_papers_in_the_global_view(run_graph_js):
    run_graph_js(r"""
const otherPaper = {id: 'research:other-paper', name: '第二篇基础导入论文', type: 'PAPER'};
overview.page_types.paper = 2;
response = {
  ...payload, nodes: [...nodes, otherPaper],
  stats: {nodes: 4, edges: 2}, node_types: {PAPER: 2, METHOD: 1, DATASET: 1},
};
await sandbox.loadGraph();
const graphRequest = requests.find(path => path.startsWith('/api/graph/research?'));
assert(graphRequest.startsWith('/api/graph/research?center=__all__&'));
assert.strictEqual(state.graph.center, '__all__');
assert.strictEqual(state.graph.nodes.filter(node => node.type === 'PAPER').length, 2);
assertSvgObjects(response.nodes, edges);
assert(element('#graph-global').classList.contains('active'));
assert(element('#graph-view-badge').textContent.includes('全局'));
assert(!element('#graph-view-badge').textContent.includes('一跳'));
assert(element('#graph-canvas').innerHTML.includes(otherPaper.id));
assert(element('#graph-type-filters').innerHTML.includes('PAPER'));
assert(element('#graph-type-filters').innerHTML.includes('2'));
const paperList = element('#graph-paper-list');
assert(!paperList.classList.contains('hidden'));
assert.strictEqual((paperList.innerHTML.match(/data-graph-paper=/g) || []).length, 2);
assert(paperList.innerHTML.includes(`data-graph-paper="${otherPaper.id}"`));
assert(paperList.innerHTML.includes(otherPaper.name));
""")


def test_global_paper_navigation_opens_the_chosen_paper_locally(run_graph_js):
    run_graph_js(r"""
const otherPaper = {id: 'research:other-paper', name: '第二篇基础导入论文', type: 'PAPER'};
response = {...payload, nodes: [...nodes, otherPaper]};
await sandbox.loadGraph();
const button = sandbox.$$('[data-graph-paper]', element('#graph-paper-list'))
  .find(item => item.dataset.graphPaper === otherPaper.id);
assert(button && button.listeners.click);
response = {nodes: [otherPaper], edges: [], center: otherPaper.id,
            stats: {nodes: 4, edges: 2}, node_types: {PAPER: 1}};
await button.listeners.click();
assert(requests.some(path => path.startsWith('/api/graph/research?center=' + encodeURIComponent(otherPaper.id))));
assert.strictEqual(state.graph.center, otherPaper.id);
assert.strictEqual(state.graph.selectedId, otherPaper.id);
assert(element('#graph-view-badge').textContent.includes('局部'));
assert(element('#graph-paper-list').classList.contains('hidden'));
assertSvgObjects([otherPaper], []);
""")


def test_overview_failure_does_not_hide_the_graph(run_graph_js):
    run_graph_js(r"""
sandbox.api = async path => {
  requests.push(path);
  if (path === '/api/overview') throw new Error('overview is unavailable');
  return payload;
};
await sandbox.loadGraph();
assert.strictEqual(state.graph.center, '__all__');
assertSvgObjects(nodes, edges);
assert(element('#graph-empty-status').classList.contains('hidden'));
assert(!element('#graph-status').textContent.includes('加载失败'));
""")


def test_local_metrics_distinguish_uploaded_global_and_visible_papers(run_graph_js):
    run_graph_js(r"""
await sandbox.loadGraph('');
const metrics = element('#graph-stats').innerHTML;
assert(metrics.includes(':5:已上传资料'));
assert(metrics.includes(':4:全库论文节点'));
assert(metrics.includes(':1:当前视图论文'));
assert(metrics.includes(':2:当前视图关系'));
assert(element('#graph-library-note').textContent.includes('局部') || element('#graph-library-note').innerHTML.includes('局部'));
""")


def test_global_view_includes_unconnected_objects_without_fabricated_edges(run_graph_js):
    run_graph_js(r"""
const isolated = {id: 'research:isolated', name: '未连线主题', type: 'TOPIC'};
response = {...payload, nodes: [...nodes, isolated], node_types: {...payload.node_types, TOPIC: 1}};
await sandbox.loadGraph('__all__');
assert.strictEqual(state.graph.center, '__all__');
assert.strictEqual(state.graph.nodes.length, 4);
assert.strictEqual(state.graph.edges.length, 2);
assertSvgObjects(response.nodes, edges);
assert(element('#graph-global').classList.contains('active'));
assert(element('#graph-global').textContent.includes('返回全图'));
assert(!element('#graph-canvas').innerHTML.includes('graph-section-title'));
assert(element('#graph-stage-subtitle').textContent.includes('共享知识'));
""")


@pytest.mark.parametrize("center", ["__all__", ""])
def test_svg_graphs_use_type_specific_glyphs(run_graph_js, center):
    run_graph_js("await sandbox.loadGraph(" + repr(center) + ");\n" + r"""
const markup = element('#graph-canvas').innerHTML;
for(const tag of ['rect','path','polygon']) assert(markup.includes('<'+tag+' class="graph-node-core"'));
assert(sandbox.graphGlyph('TOPIC',12).startsWith('<circle'));
assert.strictEqual((markup.match(/class="graph-node-core"/g) || []).length,nodes.length);
assert(!markup.includes('<rect class="graph-node-card"'));
assert(!markup.includes('graph-section-title'));
assertSvgObjects(nodes, edges);
""")


def test_api_failure_displays_an_escaped_error_instead_of_a_blank_canvas(run_graph_js):
    run_graph_js(r"""
element('#graph-canvas').innerHTML = 'old graph';
response = new Error('网络失效 <script>bad()</script>');
await sandbox.loadGraph();
assert.strictEqual(element('#graph-canvas').innerHTML, '');
const message = element('#graph-empty-status').innerHTML;
assert(message.includes('暂时无法读取图谱'));
assert(message.includes('&lt;script&gt;'));
assert(!message.includes('<script>'));
assert(!element('#graph-empty-status').classList.contains('hidden'));
assert.strictEqual(element('#graph-status').textContent, '加载失败');
assert.strictEqual(state.graph.nodes.length, 0);
assert.strictEqual(state.graph.edges.length, 0);
""")


def test_chinese_labels_preserve_short_english_terms_and_escape_titles(run_graph_js):
    run_graph_js(r"""
const lines = sandbox.graphLabelLines('BERT提示学习（BERT-Prompt）', 174);
assert.strictEqual(Array.from(lines).join(''), 'BERT提示学习（BERT-Prompt）');
assert(lines.some(line => line.includes('BERT-Prompt')));
const longLines = sandbox.graphLabelLines('一篇很长很长很长很长很长很长很长的论文标题', 150);
assert.strictEqual(longLines.length, 2);
assert(longLines[1].endsWith('…'));
response = {...payload, nodes: nodes.map(node => ({...node, name: '<script>bad()</script>'}))};
await sandbox.loadGraph();
const markup = element('#graph-canvas').innerHTML;
assert(markup.includes('&lt;script&gt;'));
assert(!markup.includes('<script>'));
""")


def test_graph_search_matches_declared_aliases_without_extra_nodes(run_graph_js):
    run_graph_js(r"""
response = {...payload, nodes: nodes.map(node => node.type === 'METHOD'
  ? {...node, name: '低秩适配（LoRA）', original_name: 'LoRA', aliases: ['Low-Rank Adaptation (LoRA)', '低秩适应']}
  : node)};
await sandbox.loadGraph();
const method = state.graph.nodes.find(node => node.type === 'METHOD');
assert(sandbox.graphNodeMatches(method, 'low-rank adaptation'));
assert(sandbox.graphNodeMatches(method, '低秩适应'));
assert(!sandbox.graphNodeMatches(method, 'qlora'));
element('#graph-search').value = 'Low-Rank Adaptation';
sandbox.renderGraph();
assert.strictEqual(element('#graph-status').textContent, '1 个匹配对象');
assertSvgObjects(response.nodes, edges);
""")


def test_wiki_source_count_does_not_count_several_quotes_as_several_papers(run_graph_js):
    run_graph_js(r"""
const start = source.indexOf('function wikiSourceCount(');
const end = source.indexOf('function evidenceMarkup(', start);
vm.runInContext(source.slice(start, end), sandbox);
const citations = [1, 2, 3].map(page => ({source_id:'paper-a', page_number:page}));
assert.strictEqual(sandbox.wikiSourceCount(citations), 1);
assert.strictEqual(citations.length, 3, 'Distinct evidence objects must remain intact');
assert.strictEqual(sandbox.wikiSourceCount([...citations,{source_id:'paper-b'}]), 2);
assert.strictEqual(sandbox.wikiSourceCount([]), 0);
assert.strictEqual(sandbox.wikiSourceCount([
  {file_url:'/api/documents/paper-a/file#page=1'},
  {file_url:'/api/documents/paper-a/file#page=2'},
]), 1);
assert(source.includes('state.modelConfigured && sourceCount >= 2'));
""")


def test_empty_graph_and_empty_filters_have_distinct_messages(run_graph_js):
    run_graph_js(r"""
response = {nodes: [], edges: [], stats: {nodes: 0, edges: 0}, node_types: {}};
await sandbox.loadGraph();
assertSvgObjects([], []);
assert(element('#graph-empty-status').innerHTML.includes('还没有知识对象'));
assert(!element('#graph-empty-status').classList.contains('hidden'));
response = payload;
await sandbox.loadGraph();
state.graph.visibleTypes.clear();
sandbox.renderGraph();
assertSvgObjects([], []);
assert(element('#graph-empty-status').innerHTML.includes('当前筛选没有对象'));
assert.strictEqual(state.graph.nodes.length, nodes.length);
""")


def test_g6_load_renders_the_same_real_nodes_and_edges(run_graph_js):
    run_graph_js(r"""
let captured, rendered = 0, selected;
class FakeGraph {
  constructor(options) { captured = options; }
  on() {}
  render() { rendered += 1; return Promise.resolve(); }
  setElementState(value) { selected = value; return Promise.resolve(); }
  destroy() {}
}
sandbox.window.G6 = {Graph: FakeGraph};
state.graph.renderer = 'g6';
await sandbox.loadGraph('');
await Promise.resolve();
assert.strictEqual(rendered, 1, 'Selecting the initial node must not recreate the renderer');
assert.deepStrictEqual(Array.from(captured.data.nodes, value => value.id), nodes.map(value => value.id));
assert.deepStrictEqual(Array.from(captured.data.edges, value => value.id), edges.map(value => value.id));
assert(element('#graph-canvas').classList.contains('hidden'));
assert(!element('#graph-g6').classList.contains('hidden'));
assert.strictEqual(state.graph.selectedId, nodes[0].id);
assert(selected);
""")


@pytest.mark.parametrize("failure", ["constructor", "render"])
def test_g6_failures_restore_the_local_renderer(run_graph_js, failure):
    run_graph_js("const failure = " + repr(failure) + ";\n" + r"""
let destroyed = 0;
class FailingGraph {
  constructor() { if (failure === 'constructor') throw new Error('G6 unavailable'); }
  on() {}
  render() { return Promise.reject(new Error('G6 layout unavailable')); }
  destroy() { destroyed += 1; }
}
sandbox.window.G6 = {Graph: FailingGraph};
state.graph.renderer = 'g6';
await sandbox.loadGraph();
await new Promise(resolve => setImmediate(resolve));
assert.strictEqual(state.graph.renderer, 'svg');
assert.strictEqual(state.graph.g6, null);
assertSvgObjects(nodes, edges);
assert(toasts.some(message => message.includes('本地布局')));
if (failure === 'render') assert.strictEqual(destroyed, 1);
""")


@pytest.mark.parametrize("width", [360, 920])
def test_large_global_and_mobile_layouts_have_finite_coordinates(run_graph_js, width):
    run_graph_js("element('#graph-canvas').clientWidth = " + str(width) + ";\n" + r"""
const many = Array.from({length: 45}, (_, index) => ({
  id: 'research:extra' + index, name: '一个很长的科研对象标题_' + index,
  type: ['METHOD', 'DATASET', 'TOPIC'][index % 3],
}));
response = {...payload, nodes: [...nodes, ...many]};
await sandbox.loadGraph('__all__');
const before = JSON.stringify({nodes: state.graph.nodes, edges: state.graph.edges});
const positions = sandbox.graphPositions(state.graph.nodes, state.graph.edges);
assert.strictEqual(positions.size, response.nodes.length);
for (const [id, position] of positions) {
  assert(response.nodes.some(node => node.id === id));
  for (const field of ['x', 'y', 'r', 'w', 'h']) assert(Number.isFinite(position[field]), id + ':' + field);
  assert(position.r > 0);
}
assert(Number.isFinite(state.graph.dimensions.width));
assert(Number.isFinite(state.graph.dimensions.height));
assert.strictEqual(state.graph.dimensions.mobile, element('#graph-canvas').clientWidth < 680);
assert.strictEqual(state.graph.dimensions.viewportHeight, state.graph.dimensions.mobile ? 460 : 600);
assert(state.graph.dimensions.height>=state.graph.dimensions.viewportHeight);
assert.strictEqual(element('#graph-canvas').attributes.viewBox,
  '0 0 '+state.graph.dimensions.width+' '+state.graph.dimensions.height);
assert(!element('#graph-canvas').style.height, 'CSS must be able to resize the map when the workbench changes width');
assert.strictEqual(before, JSON.stringify({nodes: state.graph.nodes, edges: state.graph.edges}));
assertSvgObjects(response.nodes, edges);
""")


def test_force_layout_is_deterministic_and_cached_across_ui_changes(run_graph_js):
    run_graph_js(r"""
await sandbox.loadGraph('__all__');
const positions = sandbox.graphPositions(state.graph.nodes, state.graph.edges);
const snapshot = () => JSON.stringify(Array.from(sandbox.graphPositions(state.graph.nodes, state.graph.edges)));
const before = snapshot();
assert(state.graph.layout, 'Offline force positions must have a cache');
const cache = state.graph.layout.positions;
await sandbox.selectGraphNode(nodes[1].id);
element('#graph-search').value = '真实';
sandbox.renderGraph();
state.graph.scale = 1.4;
state.graph.panX = 27;
state.graph.panY = -13;
sandbox.renderGraph();
assert.strictEqual(snapshot(), before, 'Selection, search and zoom must not move node coordinates');
assert.strictEqual(state.graph.layout.positions, cache, 'Non-structural UI changes must reuse the force cache');
state.graph.layout = null;
state.graph.layouts?.clear();
assert.strictEqual(snapshot(), before, 'Identical graph inputs must produce deterministic positions');
""")


def test_force_layout_responds_to_true_edges_without_mutating_graph_data(run_graph_js):
    run_graph_js(r"""
await sandbox.loadGraph('__all__');
const before = JSON.stringify({nodes: state.graph.nodes, edges: state.graph.edges});
const realEdges=state.graph.edges;state.graph.edges=[];
const disconnected = sandbox.graphPositions(state.graph.nodes, []);
const disconnectedPositions = new Map(Array.from(disconnected, ([id, position]) => [id, {...position}]));
state.graph.edges=realEdges;
const linked = sandbox.graphPositions(state.graph.nodes, state.graph.edges);
assert(nodes.some(node => Math.hypot(linked.get(node.id).x - disconnectedPositions.get(node.id).x,
  linked.get(node.id).y - disconnectedPositions.get(node.id).y) > 1), 'Real springs must affect the layout');
for (const a of nodes) for (const b of nodes) {
  if (a.id >= b.id) continue;
  const u = linked.get(a.id), v = linked.get(b.id);
  assert(Math.hypot(u.x - v.x, u.y - v.y) >= u.r + v.r - 2, 'Collision force must keep node circles distinct');
}
assert.strictEqual(JSON.stringify({nodes: state.graph.nodes, edges: state.graph.edges}), before);
""")


def test_circle_edges_start_and_end_at_node_boundaries(run_graph_js):
    run_graph_js(r"""
const a = {x: 110, y: 120, r: 18, w: 36, h: 36};
const b = {x: 310, y: 270, r: 26, w: 52, h: 52};
const geometry = sandbox.graphEdgeGeometry(a, b);
assert(Number.isFinite(geometry.x) && Number.isFinite(geometry.y));
assert(!/NaN|Infinity/.test(geometry.path));
const numbers = geometry.path.match(/-?\d+(?:\.\d+)?(?:e[+-]?\d+)?/gi).map(Number);
const start = {x: numbers[0], y: numbers[1]};
const end = {x: numbers.at(-2), y: numbers.at(-1)};
const distance = (u, v) => Math.hypot(u.x - v.x, u.y - v.y);
assert(Math.abs(distance(start, a) - a.r) <= 6, 'Source edge must exit the circle perimeter');
assert(Math.abs(distance(end, b) - b.r) <= 10, 'Target edge must enter the circle perimeter with arrow clearance');
assert(distance(start, a) > 0 && distance(end, b) > 0);
""")


@pytest.mark.parametrize("zoom", [1, 1.6])
def test_dragging_a_node_changes_only_its_cached_position(run_graph_js, zoom):
    run_graph_js("state.graph.scale = " + str(zoom) + ";\n" + r"""
await sandbox.loadGraph('__all__');
state.graph.scale = """ + str(zoom) + r""";
state.graph.panX = 21; state.graph.panY = -8;
const positions = sandbox.graphPositions(state.graph.nodes, state.graph.edges);
const original = new Map(Array.from(positions, ([id, position]) => [id, {...position}]));
const node = sandbox.$$('[data-graph-node]', element('#graph-canvas')).find(item => item.dataset.graphNode === nodes[0].id);
const point = screenPoint(positions.get(nodes[0].id));
sandbox.graphPointerDown(pointerEvent(node, point.x, point.y));
sandbox.graphPointerMove(pointerEvent(node, point.x + 48 * state.graph.scale, point.y + 22 * state.graph.scale));
sandbox.graphPointerUp(pointerEvent(node, point.x + 48 * state.graph.scale, point.y + 22 * state.graph.scale));
const moved = sandbox.graphPositions(state.graph.nodes, state.graph.edges);
assert(Math.abs(moved.get(nodes[0].id).x - original.get(nodes[0].id).x - 48) < .01);
assert(Math.abs(moved.get(nodes[0].id).y - original.get(nodes[0].id).y - 22) < .01);
for (const id of [nodes[1].id, nodes[2].id]) {
  assert.strictEqual(moved.get(id).x, original.get(id).x);
  assert.strictEqual(moved.get(id).y, original.get(id).y);
}
assert.strictEqual(state.graph.panX, 21);
assert.strictEqual(state.graph.panY, -8);
assert.strictEqual(state.graph.selectedId,nodes[0].id,'Dragging an unselected node selects it');
assert.strictEqual(node.attributes.transform, `translate(${moved.get(nodes[0].id).x} ${moved.get(nodes[0].id).y})`);
assert.strictEqual(element('svg-edge:path:' + edges[0].id).attributes.d,
  sandbox.graphEdgeGeometry(moved.get(edges[0].source), moved.get(edges[0].target)).path);
assert.strictEqual(element('#graph-canvas').capturedPointers.size, 0);
assertSvgObjects(nodes, edges);
""")


def test_pointer_cancel_and_other_pointer_ids_do_not_select_or_move_nodes(run_graph_js):
    run_graph_js(r"""
await sandbox.loadGraph('__all__');
const node = sandbox.$$('[data-graph-node]', element('#graph-canvas'))[0];
const before = JSON.stringify(Array.from(state.graph.layout.positions));
sandbox.graphPointerDown(pointerEvent(node, 100, 120, 7));
sandbox.graphPointerMove(pointerEvent(node, 180, 190, 8));
sandbox.graphPointerUp(pointerEvent(node, 180, 190, 8));
assert.strictEqual(JSON.stringify(Array.from(state.graph.layout.positions)), before);
assert(state.graph.dragging, 'Another pointer must not end the active drag');
sandbox.graphPointerUp({...pointerEvent(node, 100, 120, 7), type: 'pointercancel'});
assert(!state.graph.selectedId);
assert(!state.graph.dragging);
assert.strictEqual(element('#graph-canvas').capturedPointers.size, 0);
sandbox.graphPointerDown({...pointerEvent(node, 100, 120, 9), button: 2});
assert(!state.graph.dragging, 'A secondary mouse button must not start a graph drag');
assert.strictEqual(element('#graph-canvas').capturedPointers.size, 0);
""")


def test_node_keyboard_access_remains_available(run_graph_js):
    run_graph_js(r"""
await sandbox.loadGraph('__all__');
const node = sandbox.$$('[data-graph-node]', element('#graph-canvas')).find(item => item.dataset.graphNode === nodes[1].id);
assert(node.listeners.keydown);
let prevented = false;
node.listeners.keydown({key: 'Enter', preventDefault() { prevented = true; }});
assert(prevented);
assert.strictEqual(state.graph.selectedId, nodes[1].id);
assert(element('#graph-detail').innerHTML.includes(nodes[1].name));
""")


def test_drag_handles_svg_css_scaling_and_zoom_together(run_graph_js):
    run_graph_js(r"""
await sandbox.loadGraph('__all__');
const svg = element('#graph-canvas');
svg.getBoundingClientRect = () => ({left: 10, top: 20, width: 460, height: 300});
state.graph.scale = 2;
const node = sandbox.$$('[data-graph-node]', svg).find(item => item.dataset.graphNode === nodes[0].id);
const before = {...state.graph.layout.positions.get(nodes[0].id)};
sandbox.graphPointerDown(pointerEvent(node, 100, 120));
sandbox.graphPointerMove(pointerEvent(node, 118, 132));
sandbox.graphPointerUp(pointerEvent(node, 118, 132));
const after = state.graph.layout.positions.get(nodes[0].id);
assert(Math.abs(after.x - before.x - 18) < .01, 'viewBox/CSS ratio and zoom must cancel here');
assert(Math.abs(after.y - before.y - 12) < .01);
""")


def test_a_node_pointer_click_still_opens_the_details(run_graph_js):
    run_graph_js(r"""
await sandbox.loadGraph('__all__');
const positions = sandbox.graphPositions(state.graph.nodes, state.graph.edges);
const node = sandbox.$$('[data-graph-node]', element('#graph-canvas')).find(item => item.dataset.graphNode === nodes[1].id);
const point = screenPoint(positions.get(nodes[1].id));
sandbox.graphPointerDown(pointerEvent(node, point.x, point.y));
sandbox.graphPointerUp(pointerEvent(node, point.x, point.y));
assert.strictEqual(state.graph.selectedId, nodes[1].id);
assert(element('#graph-detail').innerHTML.includes(nodes[1].name));
assert.strictEqual(element('#graph-canvas').capturedPointers.size, 0);
""")


def test_dense_mobile_graph_keeps_all_objects_with_compact_labels(run_graph_js):
    run_graph_js(r"""
element('#graph-canvas').clientWidth = 358;
const many = Array.from({length: 40}, (_, i) => ({
  id: 'research:dense' + i, name: '完整对象名称_' + i, type: 'METHOD',
}));
response = {...payload, nodes: [...nodes, ...many]};
await sandbox.loadGraph('__all__');
assert(state.graph.dimensions.compact);
assertSvgObjects(response.nodes, edges);
assert(element('#graph-canvas').innerHTML.includes('data-label-visible="false"'));
assert(element('.graph-canvas-hint').textContent.includes('缩放'));
element('#graph-search').value = '完整对象名称_7';
sandbox.renderGraph();
assert(element('#graph-canvas').innerHTML.includes('search-match'));
assert(element('#graph-status').textContent.includes('1 个匹配对象'));
""")


def test_returning_to_global_clears_local_selection_not_other_papers(run_graph_js):
    run_graph_js(r"""
await sandbox.loadGraph('');
assert.strictEqual(state.graph.selectedId, nodes[0].id);
const otherPaper = {id: 'research:other-paper', name: '另一篇真实论文', type: 'PAPER'};
response = {...payload, nodes: [...nodes, otherPaper]};
await sandbox.loadGraph('__all__');
assert.strictEqual(state.graph.selectedId, '');
assertSvgObjects(response.nodes, edges);
assert(!element('#graph-canvas').innerHTML.includes('graph-force-node selected'));
assert(element('#graph-paper-list').innerHTML.includes(otherPaper.id));
""")


def test_dragging_the_background_pans_without_moving_nodes(run_graph_js):
    run_graph_js(r"""
await sandbox.loadGraph('__all__');
const before = JSON.stringify(Array.from(sandbox.graphPositions(state.graph.nodes, state.graph.edges)));
const background = {closest() { return null; }};
sandbox.graphPointerDown(pointerEvent(background, 40, 50));
sandbox.graphPointerMove({...pointerEvent(background, 72, 68), movementX: 32, movementY: 18});
sandbox.graphPointerUp(pointerEvent(background, 72, 68));
assert.strictEqual(state.graph.panX, 32);
assert.strictEqual(state.graph.panY, 18);
assert.strictEqual(JSON.stringify(Array.from(sandbox.graphPositions(state.graph.nodes, state.graph.edges))), before);
assert.strictEqual(element('#graph-canvas').capturedPointers.size, 0);
""")


def test_a_late_request_does_not_overwrite_a_newer_global_graph(run_graph_js):
    run_graph_js(r"""
let resolveLocal;
sandbox.api = path => {
  requests.push(path);
  if (path === '/api/overview') return Promise.resolve(overview);
  if (path.includes('center=__all__')) return Promise.resolve({...payload, nodes: [...nodes, {id: 'research:new', name: '新主题', type: 'TOPIC'}]});
  return new Promise(resolve => { resolveLocal = resolve; });
};
const local = sandbox.loadGraph('');
await sandbox.loadGraph('__all__');
resolveLocal(payload);
await local;
assert.strictEqual(state.graph.center, '__all__');
assert.strictEqual(state.graph.nodes.length, 4);
assert(element('#graph-canvas').innerHTML.includes('research:new'));
""")


def test_extracted_associations_are_dashed_and_can_be_hidden(run_graph_js):
    run_graph_js(r"""
const extracted={id:'edge:extracted',source:nodes[0].id,target:nodes[2].id,
  semantic:'EXTRACTED_ASSOCIATION',label:'抽取关联（待核验）'};
response={...payload,edges:[edges[0],extracted]};
await sandbox.loadGraph('__all__');
const markup=element('#graph-canvas').innerHTML;
assert(markup.includes('stroke-dasharray="6 5"'));
const dashed=markup.match(/<path class="graph-edge [^>]*stroke-dasharray[^>]*>/)[0];
assert(!dashed.includes('marker-end'), 'Extraction alone must not imply a directional experiment');
await sandbox.selectGraphNode(nodes[0].id);
assert(element('#graph-detail').innerHTML.includes('不代表已核验'));
element('#graph-show-extracted').checked=false;sandbox.renderGraph();
assert(!element('#graph-canvas').innerHTML.includes('data-graph-edge="edge:extracted"'));
assertSvgObjects([],[]);
element('#graph-show-extracted').checked=true;sandbox.renderGraph();
assertSvgObjects(nodes,[edges[0],extracted]);
""")


def test_g6_uses_dashed_style_for_unverified_wiki_and_extraction_links(run_graph_js):
    run_graph_js(r"""
let options;
class FakeGraph {
  constructor(value){options=value;}on(){}destroy(){}render(){return Promise.resolve();}
}
sandbox.window.G6={Graph:FakeGraph};state.graph.renderer='g6';
response={...payload,edges:[edges[0],{...edges[1],semantic:'EXTRACTED_ASSOCIATION'}]};
await sandbox.loadGraph('__all__');
assert.strictEqual(options.data.edges[0].style.endArrow,false);
assert.deepStrictEqual(Array.from(options.data.edges[0].style.lineDash),[6,5]);
assert.strictEqual(options.data.edges[1].style.endArrow,false);
assert.deepStrictEqual(Array.from(options.data.edges[1].style.lineDash),[6,5]);
""")



def test_hiding_extraction_links_prunes_orphans_and_clears_hidden_selection(run_graph_js):
    run_graph_js(r"""
const other={id:'other-paper',name:'尚无已支持关联的论文',type:'PAPER'};
const verified=verifiedDatasetEdge();
response={...payload,nodes:[...nodes,other],edges:[edges[0],verified]};
await sandbox.loadGraph('__all__');
await sandbox.selectGraphNode(nodes[1].id);
element('#graph-show-extracted').checked=false;sandbox.renderGraph();
assertSvgObjects([nodes[0],nodes[2]],[verified]);
assert.strictEqual(state.graph.selectedId,'');
assert(!element('#graph-detail').innerHTML.includes('证据约束方法'));
assert.strictEqual(state.graph.nodes.length,4,'Underlying graph must remain intact');
assert.strictEqual(state.graph.edges.length,2);
await sandbox.selectGraphNode(nodes[0].id);
assert(element('#graph-detail').innerHTML.includes('1 条关联'));
assert(!element('#graph-detail').innerHTML.includes('抽取关联（待核验）'));
element('#graph-show-extracted').checked=true;sandbox.refreshGraphFilter();
assert(element('#graph-detail').innerHTML.includes('2 条关联'));
assertSvgObjects([...nodes,other],[edges[0],verified]);
""")


def test_existing_relations_view_prunes_after_type_and_relation_filters(run_graph_js):
    run_graph_js(r"""
const verified=verifiedDatasetEdge();response={...payload,edges:[edges[0],verified]};
await sandbox.loadGraph('__all__');
element('#graph-show-extracted').checked=false;
state.graph.visibleTypes.delete('METHOD');sandbox.renderGraph();
assertSvgObjects([nodes[0],nodes[2]],[verified]);
state.graph.visibleTypes.add('METHOD');
element('#graph-edge-filter').value='REFERENCES_METHOD';sandbox.renderGraph();
assertSvgObjects([],[]);
element('#graph-edge-filter').value='TESTED_ON';sandbox.renderGraph();
assertSvgObjects([nodes[0],nodes[2]],[verified]);
element('#graph-edge-filter').value='TRAINED_ON';sandbox.renderGraph();
assertSvgObjects([],[]);
assert(element('#graph-empty-status').innerHTML.includes('当前筛选没有原文支持关系'));
""")


def test_g6_existing_relations_view_keeps_only_connected_endpoints(run_graph_js):
    run_graph_js(r"""
let captured,destroyed=0;
class FakeGraph {
  constructor(options){captured=options;}on(){}render(){return Promise.resolve();}
  destroy(){destroyed++;}setElementState(){return Promise.resolve();}
}
sandbox.window.G6={Graph:FakeGraph};state.graph.renderer='g6';
const verified=verifiedDatasetEdge();response={...payload,edges:[edges[0],verified]};
await sandbox.loadGraph('__all__');
element('#graph-show-extracted').checked=false;sandbox.renderGraph();
assert.deepStrictEqual(Array.from(captured.data.nodes,n=>n.id),[nodes[0].id,nodes[2].id]);
assert.strictEqual(captured.data.edges.length,1);
element('#graph-edge-filter').value='REFERENCES_METHOD';sandbox.renderGraph();
assert.strictEqual(state.graph.g6,null);
assert(destroyed>=2);
assert(element('#graph-g6').classList.contains('hidden'));
""")


@pytest.mark.parametrize("zoom", [0.6, 1.8])
def test_multiselect_drag_preserves_offsets_and_supports_undo_redo(run_graph_js, zoom):
    run_graph_js("const zoom="+str(zoom)+r""";
await sandbox.loadGraph('__all__');state.graph.scale=zoom;state.graph.panX=31;state.graph.panY=-12;
sandbox.graphSelect([nodes[0].id,nodes[1].id]);
const before=new Map([...state.graph.positions].map(([id,p])=>[id,{...p}]));
const node=sandbox.$$('[data-graph-node]',element('#graph-canvas'))[0];
const p=screenPoint(before.get(node.dataset.graphNode));
sandbox.graphPointerDown(pointerEvent(node,p.x,p.y));
sandbox.graphPointerMove(pointerEvent(node,p.x+40*zoom,p.y-25*zoom));
sandbox.graphPointerUp(pointerEvent(node,p.x+40*zoom,p.y-25*zoom));
for(const id of [nodes[0].id,nodes[1].id]){
  assert(Math.abs(state.graph.positions.get(id).x-before.get(id).x-40)<.01);
  assert(Math.abs(state.graph.positions.get(id).y-before.get(id).y+25)<.01);
}
assert.strictEqual(state.graph.positions.get(nodes[2].id).x,before.get(nodes[2].id).x);
assert.strictEqual(state.graph.selection.size,2);
assert(element('#graph-detail').innerHTML.includes('已选 2 个对象'));
sandbox.graphHistory();
assert(Math.abs(state.graph.positions.get(nodes[0].id).x-before.get(nodes[0].id).x)<.01);
sandbox.graphHistory(true);
assert(Math.abs(state.graph.positions.get(nodes[0].id).x-before.get(nodes[0].id).x-40)<.01);
""")


def test_ctrl_click_and_shift_box_use_the_same_explicit_selection(run_graph_js):
    run_graph_js(r"""
await sandbox.loadGraph('__all__');
const els=sandbox.$$('[data-graph-node]',element('#graph-canvas'));
for(const el of els.slice(0,2)){
  const p=screenPoint(state.graph.positions.get(el.dataset.graphNode));
  const e={...pointerEvent(el,p.x,p.y),ctrlKey:true};
  sandbox.graphPointerDown(e);sandbox.graphPointerUp(e);
}
assert.strictEqual(state.graph.selection.size,2);
const positions=[...state.graph.positions.values()];
const left=Math.min(...positions.map(p=>p.x))-10,top=Math.min(...positions.map(p=>p.y))-10;
const right=Math.max(...positions.map(p=>p.x))+10,bottom=Math.max(...positions.map(p=>p.y))+10;
state.graph.scale=1.4;state.graph.panX=25;state.graph.panY=-17;
const a=screenPoint({x:left,y:top}),b=screenPoint({x:right,y:bottom}),bg={closest:()=>null};
sandbox.graphPointerDown({...pointerEvent(bg,a.x,a.y),shiftKey:true});
sandbox.graphPointerMove(pointerEvent(bg,b.x,b.y));sandbox.graphPointerUp(pointerEvent(bg,b.x,b.y));
assert.strictEqual(state.graph.selection.size,3);
assert(element('#graph-brush').classList.contains('hidden'));
""")


def test_one_hop_selection_does_not_recursively_follow_shared_entities(run_graph_js):
    run_graph_js(r"""
const other={id:'second',name:'另一篇论文',type:'PAPER'};
response={...payload,nodes:[...nodes,other],edges:[...edges,{id:'shared',source:other.id,target:nodes[1].id,semantic:'REFERENCES_METHOD'}]};
await sandbox.loadGraph('__all__');sandbox.graphSelect([nodes[0].id]);sandbox.graphNeighbors();
assert.strictEqual(state.graph.selection.size,3);assert(!state.graph.selection.has(other.id));
const p=state.graph.positions.get(nodes[1].id);const x=p.x;
sandbox.graphAction('pin');
const el=sandbox.$$('[data-graph-node]',element('#graph-canvas'))[0],screen=screenPoint(state.graph.positions.get(el.dataset.graphNode));
sandbox.graphPointerDown(pointerEvent(el,screen.x,screen.y));sandbox.graphPointerMove(pointerEvent(el,screen.x+50,screen.y));sandbox.graphPointerUp(pointerEvent(el,screen.x+50,screen.y));
assert.strictEqual(state.graph.positions.get(nodes[1].id).x,x,'Pinned nodes must not move');
sandbox.graphAction('layout');
assert.strictEqual(state.graph.positions.get(nodes[1].id).x,x,'Rearranging must respect pins');
sandbox.graphAction('pin');assert.strictEqual(state.graph.pinned.size,0);
""")


def test_hiding_and_restoring_is_view_only_and_undoable(run_graph_js):
    run_graph_js(r"""
await sandbox.loadGraph('__all__');const raw=JSON.stringify([state.graph.nodes,state.graph.edges]);
sandbox.graphSelect([nodes[1].id]);sandbox.graphAction('hide');
assert(!sandbox.visibleResearchGraph().nodes.some(n=>n.id===nodes[1].id));
assert.strictEqual(state.graph.selection.size,0);
sandbox.graphHistory();assert.strictEqual(sandbox.visibleResearchGraph().nodes.length,3);
sandbox.graphHistory(true);assert.strictEqual(sandbox.visibleResearchGraph().nodes.length,2);
sandbox.graphAction('restore');assert.strictEqual(sandbox.visibleResearchGraph().nodes.length,3);
assert.strictEqual(JSON.stringify([state.graph.nodes,state.graph.edges]),raw);
""")


def test_filters_preserve_coordinates_and_prune_multi_selection(run_graph_js):
    run_graph_js(r"""
await sandbox.loadGraph('__all__');sandbox.graphSelect(nodes.map(n=>n.id));
const before=JSON.stringify([...state.graph.positions]);
state.graph.visibleTypes.delete('METHOD');sandbox.refreshGraphFilter();
assert.strictEqual(state.graph.selection.size,2);
assert(!state.graph.selection.has(nodes[1].id));
state.graph.visibleTypes.add('METHOD');sandbox.refreshGraphFilter();
assert.strictEqual(JSON.stringify([...state.graph.positions]),before);
""")


def test_disconnected_clusters_and_dense_labels_do_not_overlap(run_graph_js):
    run_graph_js(r"""
const groups=Array.from({length:7},(_,g)=>Array.from({length:12},(_,i)=>({id:`g${g}:${i}`,name:'科研对象 '+g+' '+i,type:i?'METHOD':'PAPER'})));
response={...payload,nodes:groups.flat(),edges:groups.flatMap(group=>group.slice(1).map(n=>({id:'e'+n.id,source:group[0].id,target:n.id,semantic:'REFERENCES_METHOD'})))};
await sandbox.loadGraph('__all__');const ps=[...state.graph.positions.values()];
assert(state.graph.dimensions.width>920);
for(let i=0;i<ps.length;i++)for(let j=i+1;j<ps.length;j++){
  const a=ps[i],b=ps[j];
  assert(Math.abs(a.x-b.x)>=(a.w+b.w)/2 || Math.abs(a.y-b.y)>=(a.h+b.h)/2,'Label footprints must not overlap');
}
assertSvgObjects(response.nodes,response.edges);
""")


def test_g6_search_selection_and_group_drag_keep_one_renderer(run_graph_js):
    run_graph_js(r"""
let created=0,updates=[];
class FakeGraph{
  constructor(){created++;}on(){}destroy(){}render(){return Promise.resolve();}
  updateNodeData(data){updates=data;}draw(){return Promise.resolve();}setElementState(){return Promise.resolve();}
}
sandbox.window.G6={Graph:FakeGraph};state.graph.renderer='g6';
await sandbox.loadGraph('__all__');await Promise.resolve();
const instance=state.graph.g6;sandbox.graphSelect([nodes[0].id,nodes[1].id]);
element('#graph-search').value='真实';sandbox.renderGraph();
assert.strictEqual(created,1);assert.strictEqual(state.graph.g6,instance);
const before=new Map([...state.graph.positions].map(([id,p])=>[id,{...p}]));
const host=element('#graph-g6'),pixel=sandbox.graphPixelPoint(before.get(nodes[0].id),host),bg={closest:()=>null};
const e={...pointerEvent(bg,pixel.x+10,pixel.y+20),currentTarget:host};
sandbox.graphPointerDown(e);sandbox.graphPointerMove({...e,clientX:e.clientX+30,clientY:e.clientY+20});sandbox.graphPointerUp({...e,clientX:e.clientX+30,clientY:e.clientY+20});
for(const id of [nodes[0].id,nodes[1].id])assert(Math.abs(state.graph.positions.get(id).x-before.get(id).x-30)<.01);
assert.strictEqual(created,1);assert(updates.length===3);
""")


def test_positions_and_pins_restore_only_for_same_library_and_topology(run_graph_js):
    run_graph_js(r"""
const saved=new Map();sandbox.localStorage={getItem:key=>saved.get(key)||null,setItem:(key,v)=>saved.set(key,v)};
state.libraryId='library-one';await sandbox.loadGraph('__all__');
sandbox.graphSelect([nodes[1].id]);sandbox.graphAction('pin');
const pos=state.graph.positions.get(nodes[1].id);pos.x+=55;const wanted=pos.x;sandbox.graphSave();
state.graph.positions=null;state.graph.topology=null;await sandbox.loadGraph('__all__');
assert.strictEqual(state.graph.positions.get(nodes[1].id).x,wanted);assert(state.graph.pinned.has(nodes[1].id));
state.libraryId='library-two';state.graph.positions=null;state.graph.topology=null;state.graph.pinned.clear();await sandbox.loadGraph('__all__');
assert.notStrictEqual(state.graph.positions.get(nodes[1].id).x,wanted);assert(!state.graph.pinned.size);
""")




def test_shared_entities_leave_room_between_paper_centres(run_graph_js):
    run_graph_js(r"""
const papers=Array.from({length:3},(_,i)=>({id:'paper'+i,name:'研究论文 '+i,type:'PAPER'}));
const shared=Array.from({length:5},(_,i)=>({id:'shared'+i,name:'共享方法 '+i,type:'METHOD'}));
const privateNodes=papers.flatMap((p,i)=>Array.from({length:8},(_,j)=>({id:`private${i}:${j}`,name:'独有实体 '+i+' '+j,type:'DATASET'})));
const links=papers.flatMap((p,i)=>[...shared,...privateNodes.filter(n=>n.id.startsWith('private'+i+':'))].map(n=>({id:p.id+':'+n.id,source:p.id,target:n.id,semantic:'REFERENCES_METHOD'})));
response={...payload,nodes:[...papers,...shared,...privateNodes],edges:links};
const raw=JSON.stringify(response);await sandbox.loadGraph('__all__');
for(let i=0;i<papers.length;i++)for(let j=i+1;j<papers.length;j++){
  const a=state.graph.positions.get(papers[i].id),b=state.graph.positions.get(papers[j].id);
  const gap=Math.hypot(a.x-b.x,a.y-b.y);
  assert(gap>=a.w+24 && gap<=420,'Paper centres should be distinct and fit together at reading scale');
}
assert.strictEqual(JSON.stringify(response),raw,'Spacing must never duplicate shared nodes or edges');
const snapshot=JSON.stringify([...state.graph.positions]);
sandbox.graphSelect([papers[0].id]);element('#graph-search').value='共享';sandbox.renderGraph();
assert.strictEqual(JSON.stringify([...state.graph.positions]),snapshot);
""")


def test_community_bridges_sit_between_exclusive_paper_groups(run_graph_js):
    run_graph_js(r"""
const node=(id,type)=>({id,name:id,type});
const papers=[node('a','PAPER'),node('b','PAPER')];
const entities=[node('left','METHOD'),node('right','DATASET'),node('bridge','TOPIC')];
const groups=[{id:'A',paper_ids:['a'],node_ids:['a','left','bridge']},
  {id:'B',paper_ids:['b'],node_ids:['b','right','bridge']}];
const links=[['a','left'],['a','bridge'],['b','right'],['b','bridge']].map(([source,target])=>({
  id:source+target,source,target,semantic:'STUDIES_TOPIC'}));
const graph=sandbox.graphState();Object.assign(graph,{nodes:[...papers,...entities],edges:links,
  center:'__all__',mapOptions:{mode:'global'},communities:groups});
const pos=sandbox.graphPositions(graph.nodes,graph.edges);
const centre=(ids)=>({x:ids.reduce((s,id)=>s+pos.get(id).x,0)/ids.length,y:ids.reduce((s,id)=>s+pos.get(id).y,0)/ids.length});
const left=centre(['a','left']),right=centre(['b','right']),bridge=pos.get('bridge');
const dx=right.x-left.x,dy=right.y-left.y;
const ratio=((bridge.x-left.x)*dx+(bridge.y-left.y)*dy)/(dx*dx+dy*dy);
assert(ratio>0.15&&ratio<0.85,'A shared entity must occupy the space between its communities');
assert.strictEqual(pos.size,5);
assert(bridge.r>pos.get('left').r,'Two different papers contribute to a shared entity size');
const paperX=pos.get('a').x;
pos.get('left').x=9000;
groups[1].node_ids.push('left','new');
graph.nodes.push(node('new','METHOD'));
graph.edges.push({id:'new-owner',source:'b',target:'left',semantic:'REFERENCES_METHOD'});
const grown=sandbox.graphPositions(graph.nodes,graph.edges);
assert.strictEqual(grown.get('a').x,paperX);
assert(grown.get('left').x<8000, 'An entity newly shared between communities should move into the bridge region');
""")


def test_paper_rings_follow_hops_and_type_sectors(run_graph_js):
    run_graph_js(r"""
const node=(id,type,hop)=>({id,name:id,type,hop});
const graph=sandbox.graphState(),center='focus';
Object.assign(graph,{center,nodes:[node(center,'PAPER',0),node('method','METHOD',1),node('dataset','DATASET',1),
  node('topic','TOPIC',1),node('ref','PAPER',1),node('outer','METHOD',2)],mapOptions:{mode:'paper',depth:2},edges:[]});
const p=sandbox.graphPositions(graph.nodes,[]),f=p.get(center),dist=id=>Math.hypot(p.get(id).x-f.x,p.get(id).y-f.y);
assert.strictEqual(f.x,graph.dimensions.width/2);assert.strictEqual(f.y,graph.dimensions.height/2);
assert(p.get('method').x>f.x&&p.get('dataset').y>f.y&&p.get('topic').x<f.x&&p.get('ref').y<f.y);
assert(dist('outer')>dist('method')+60, 'Use API hop depth even if a filtered edge is absent');
""")


def test_compare_aligns_shared_and_unique_entities_in_selection_order(run_graph_js):
    run_graph_js(r"""
const node=(id,type)=>({id,name:id,type});
const graph=sandbox.graphState(),papers=['b','a'];
Object.assign(graph,{center:'__all__',nodes:[...papers.map(id=>node(id,'PAPER')),
  ...['left','both','right'].map(id=>node(id,'METHOD'))],edges:[],mapOptions:{mode:'compare',papers},
  comparison:{shared:[{id:'both',name:'资料中的共享方法名称',paper_ids:['b','a']}],
    unique:{b:[{id:'left',paper_ids:['b']}],a:[{id:'right',paper_ids:['a']}]}}});
const xs=()=>{const p=sandbox.graphPositions(graph.nodes,[]);return ids=>ids.map(id=>p.get(id).x);};
const increasing=values=>values.every((x,i)=>!i||values[i-1]<x);
assert(increasing(xs()(['left','b','both','a','right'])));
assert(!graph.topology.includes('资料中的共享方法名称'),'Only object identities and ownership go in persisted layout keys');
graph.mapOptions.papers=['a','b'];
assert(increasing(xs()(['right','a','both','b','left'])), 'Swapping selected papers must swap their columns');
""")


def test_incremental_map_preserves_positions_and_limits_cache_to_year_scope(run_graph_js):
    run_graph_js(r"""
const saved=new Map();sandbox.localStorage={getItem:key=>saved.get(key)||null,setItem:(key,v)=>saved.set(key,v)};
state.libraryId='library';const g=sandbox.graphState();
Object.assign(g,{nodes:[...nodes],edges:[...edges],center:'__all__',mapOptions:{mode:'global',yearMin:2019}});
const original=sandbox.graphPositions(g.nodes,g.edges);
original.get(nodes[1].id).x+=53;g.pinned.add(nodes[1].id);sandbox.graphSave();
const before=new Map([...original].map(([id,p])=>[id,[p.x,p.y]]));
g.nodes.push({id:'added',type:'PAPER',name:'新论文'});
g.edges.push({id:'new-link',source:'added',target:nodes[1].id,semantic:'REFERENCES_METHOD'});
g.positions=null;g.topology=null; // Simulate opening the expanded library in a fresh tab.
const grown=sandbox.graphPositions(g.nodes,g.edges);
for(const [id,coords] of before)assert.deepStrictEqual([grown.get(id).x,grown.get(id).y],coords);
assert(g.pinned.has(nodes[1].id));
g.mapOptions.yearMin=2023;
const filtered=sandbox.graphPositions(g.nodes,g.edges);
assert(!g.pinned.size);assert.notStrictEqual(filtered.get(nodes[1].id).x,before.get(nodes[1].id)[0]);
g.mapOptions.yearMin=2019;
assert.strictEqual(sandbox.graphPositions(g.nodes,g.edges).get(nodes[1].id).x,before.get(nodes[1].id)[0]);
assert(g.pinned.has(nodes[1].id));
""")


def test_two_communities_use_available_canvas_orientation(run_graph_js):
    run_graph_js(r"""
const graph=sandbox.graphState(),groups=['A','B'].map(prefix=>Array.from({length:25},(_,i)=>({
  id:prefix+i,name:prefix+i,type:i<3?'PAPER':'METHOD'})));
Object.assign(graph,{center:'__all__',mapOptions:{mode:'global'},nodes:groups.flat(),
  communities:groups.map(group=>({id:group[0].id,node_ids:group.map(n=>n.id),paper_ids:group.slice(0,3).map(n=>n.id)})),
  edges:groups.flatMap(group=>group.slice(3).map((n,i)=>({id:n.id,source:group[i%3].id,target:n.id,semantic:'REFERENCES_METHOD'})))});
const delta=(width,height)=>{
  Object.assign(element('#graph-canvas'),{clientWidth:width,clientHeight:height});
  const points=sandbox.graphPositions(graph.nodes,graph.edges);
  const mean=(group,axis)=>group.reduce((s,n)=>s+points.get(n.id)[axis],0)/group.length;
  return ['x','y'].map(axis=>Math.abs(mean(groups[0],axis)-mean(groups[1],axis)));
};
let [dx,dy]=delta(785,619);assert(dx>dy*2,'Wide reading area should place these communities side by side');
[dx,dy]=delta(350,590);assert(dy>dx*2,'Tall screen should stack communities');
""")
