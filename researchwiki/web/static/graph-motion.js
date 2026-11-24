// Transient displacements in graph-world units. The layout map remains the source
// of truth for pinning, dragging, history, hit testing at rest, and persistence.
window.ResearchMapMotion = (() => {
  const enter = {decay: 6.8, frequency: 7.6, duration: 920};
  const touch = {decay: 12, frequency: 9, duration: 620};
  const cellSize = 80;

  function limited(x, y, max) {
    const factor = Math.min(1, max / (Math.hypot(x, y) || 1));
    return {x: x * factor, y: y * factor};
  }

  function create({onFrame}) {
    const clock = () => window.performance.now();
    let enabled = !window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    let targets = new Map(), sceneKey, frame = null, displayed = null, gesture = null;
    let edges = [], pins = new Set(), visibleIds = null;
    const offsets = new Map(), bends = new Map(), moving = new Set();
    const visible = id => !visibleIds || visibleIds.has(id);

    function clear() {
      if (frame !== null) window.cancelAnimationFrame(frame);
      frame = null;
      moving.clear();
      offsets.clear();
      bends.clear();
      gesture = null;
      displayed = null;
    }

    // The closed-form damped spring gives the same motion at 30/60/120 Hz.
    // The finite deadline also settles immediately after a suspended browser tab.
    function sample(s, now) {
      const elapsed = Math.max(0, now - s.start);
      if (elapsed >= s.profile.duration) {
        s.x = s.toX; s.y = s.toY; s.vx = 0; s.vy = 0;
        moving.delete(s);
        if (!s.x && !s.y) s.store.delete(s.id);
        return;
      }
      const t = elapsed / 1000, {decay, frequency} = s.profile;
      const envelope = Math.exp(-decay * t), c = Math.cos(frequency * t), sin = Math.sin(frequency * t);
      const dx = s.fromX - s.toX, dy = s.fromY - s.toY;
      const bx = (s.fromVX + decay * dx) / frequency, by = (s.fromVY + decay * dy) / frequency;
      s.x = s.toX + envelope * (dx * c + bx * sin);
      s.y = s.toY + envelope * (dy * c + by * sin);
      s.vx = -decay * (s.x - s.toX) + envelope * frequency * (bx * c - dx * sin);
      s.vy = -decay * (s.y - s.toY) + envelope * frequency * (by * c - dy * sin);
    }

    function tick(now) {
      frame = null;
      for (const spring of moving) sample(spring, now);
      displayed = null;
      onFrame();
      schedule();
    }

    function schedule() {
      if (frame === null && moving.size) frame = window.requestAnimationFrame(tick);
    }

    function spring(store, id, x, y, now, initial) {
      let s = store.get(id);
      if (s && s.toX === x && s.toY === y) return;
      if (!s && !initial && !x && !y) return;
      if (s && moving.has(s)) sample(s, now);
      if (!s) s = {store, id, x: initial?.x || 0, y: initial?.y || 0, vx: 0, vy: 0};
      Object.assign(s, {start: now, fromX: s.x, fromY: s.y, fromVX: s.vx, fromVY: s.vy,
        toX: x, toY: y, profile: initial ? enter : touch});
      store.set(id, s);
      moving.add(s);
      displayed = null;
    }

    function positions() {
      if (!offsets.size) return targets;
      if (displayed) return displayed;
      displayed = new Map(targets);
      for (const [id, offset] of offsets) {
        const p = targets.get(id);
        if (p && !pins.has(id) && visible(id)) displayed.set(id, {...p, x: p.x + offset.x, y: p.y + offset.y});
      }
      return displayed;
    }

    function scene({key, positions: next, edges: links = [], communities = [], center,
                    pinned = new Set(), visibleIds: ids = null, animate = true}) {
      // Filter changes may alter eligible neighbours without changing the base layout.
      edges = links;
      if (next === targets && key === sceneKey) {
        pins = pinned;
        visibleIds = ids;
        displayed = null;
        return;
      }
      const previous = positions();
      clear();
      targets = next;
      sceneKey = key;
      pins = pinned;
      visibleIds = ids;
      if (!enabled || !animate || !next.size || !window.requestAnimationFrame) return;
      // Expand each community from its own centre. A bridge starts between its communities.
      const points = [...next].filter(([id]) => visible(id));
      const centroid = members => {
        let x = 0, y = 0, count = 0;
        for (const id of members) {
          const p = next.get(id);
          if (p && visible(id)) { x += p.x; y += p.y; count++; }
        }
        return {x: x / (count || 1), y: y / (count || 1)};
      };
      const origin = next.get(center) || centroid(next.keys()), anchors = new Map();
      for (const group of communities) {
        const members = group.visible_node_ids || group.node_ids || [], c = centroid(members);
        for (const id of members) {
          if (!next.has(id) || !visible(id)) continue;
          const anchor = anchors.get(id) || {x: 0, y: 0, count: 0};
          anchor.x += c.x; anchor.y += c.y; anchor.count++;
          anchors.set(id, anchor);
        }
      }
      const now = clock();
      for (const [id, p] of points) {
        if (pins.has(id)) continue;
        const prior = previous.get(id), anchor = anchors.get(id);
        const x = anchor ? anchor.x / anchor.count : origin.x;
        const y = anchor ? anchor.y / anchor.count : origin.y;
        const initial = prior ? limited(prior.x - p.x, prior.y - p.y, 85) :
          limited((x - p.x) * .38, (y - p.y) * .38, 85);
        if (Math.hypot(initial.x, initial.y) > .4) spring(offsets, id, 0, 0, now, initial);
      }
      schedule();
    }

    function beginDrag(ids, pinned = pins) {
      const read = positions();
      pins = pinned;
      if (!enabled || !window.requestAnimationFrame) return read;
      if (gesture) release();
      const dragged = new Set([...ids].filter(id => targets.has(id) && visible(id) && !pins.has(id)));
      if (!dragged.size) return read;
      // Hand the displayed coordinates to the drag handler; the rest of the
      // network can finish unfolding without jumping when a user grabs early.
      for (const id of dragged) {
        moving.delete(offsets.get(id));
        offsets.delete(id);
      }
      displayed = null;
      const grid = new Map();
      for (const [id, p] of targets) {
        if (!visible(id) || dragged.has(id) || pins.has(id)) continue;
        const key = Math.floor(p.x / cellSize) + "," + Math.floor(p.y / cellSize);
        if (!grid.has(key)) grid.set(key, []);
        grid.get(key).push(id);
      }
      gesture = {dragged, grid, affected: new Set()};
      return read;
    }

    function drag(ids, dx, dy, pinned = pins) {
      pins = pinned;
      if (!enabled || !Number.isFinite(dx) || !Number.isFinite(dy)) return;
      if (!gesture) beginDrag(ids, pinned);
      if (!gesture) return;
      const {dragged, grid, affected} = gesture, next = new Map(), closest = new Map();
      const now = clock(), follow = limited(dx * .2, dy * .2, 30);
      const movable = id => visible(id) && !pins.has(id);
      for (const edge of edges) {
        if (edge.trust_level === "derived") continue;
        const a = edge.source, b = edge.target;
        if (dragged.has(a) === dragged.has(b) || !movable(a) || !movable(b)) continue;
        next.set(dragged.has(a) ? b : a, follow);
      }
      // Only inspect nearby cells for collisions; no all-pairs simulation per frame.
      for (const id of dragged) {
        const a = targets.get(id);
        if (!movable(id)) continue;
        const cx = Math.floor(a.x / cellSize), cy = Math.floor(a.y / cellSize);
        for (let x = cx - 1; x <= cx + 1; x++) {
          for (let y = cy - 1; y <= cy + 1; y++) {
            for (const peer of grid.get(x + "," + y) || []) {
              if (!movable(peer)) continue;
              const b = targets.get(peer), along = next.has(peer) ? follow : {x: 0, y: 0};
              const vx = b.x + along.x - a.x, vy = b.y + along.y - a.y, distance = Math.hypot(vx, vy);
              const overlap = (a.r || 10) + (b.r || 10) + 10 - distance;
              if (overlap <= 0 || overlap <= (closest.get(peer)?.overlap || 0)) continue;
              const length = Math.hypot(dx, dy) || 1;
              const ux = distance ? vx / distance : dx / length, uy = distance ? vy / distance : dy / length;
              closest.set(peer, {overlap, x: along.x + ux * overlap * .8, y: along.y + uy * overlap * .8});
            }
          }
        }
        const pulse = limited(dx * .15, dy * .15, 15);
        spring(bends, id, pulse.x, pulse.y, now);
      }
      for (const [id, value] of closest) next.set(id, limited(value.x, value.y, 38));
      for (const [id, value] of next) spring(offsets, id, value.x, value.y, now);
      for (const id of affected) if (!next.has(id)) spring(offsets, id, 0, 0, now);
      gesture.affected = new Set(next.keys());
      schedule();
    }

    function release() {
      if (!gesture) return;
      const now = clock();
      for (const id of gesture.affected) spring(offsets, id, 0, 0, now);
      for (const id of gesture.dragged) spring(bends, id, 0, 0, now);
      gesture = null;
      schedule();
    }

    function bend(edge, a, b) {
      if (!a || !b || edge.trust_level === "derived") return 0;
      const source = bends.get(edge.source), target = bends.get(edge.target);
      if (Boolean(source) === Boolean(target)) return 0; // A rigidly moved pair stays aligned.
      const pulse = source || target, dx = b.x - a.x, dy = b.y - a.y, length = Math.hypot(dx, dy);
      // Signed projection on the edge normal. Reversing the edge preserves the physical curve.
      return length ? Math.max(-16, Math.min(16, (pulse.x * dy - pulse.y * dx) / length)) : 0;
    }

    function setEnabled(value) {
      enabled = Boolean(value);
      if (!enabled) clear();
    }

    return {scene, positions, beginDrag, drag, release, bend, cancel: clear, setEnabled};
  }

  return {create};
})();
