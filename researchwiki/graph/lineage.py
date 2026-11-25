"""Library-local community identity across full paper partitions.

Only public node IDs, display labels and presentation slots are persisted. A
compare-and-swap prevents an older concurrent request reverting a newer map.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path

_KEY = "paper_community_lineage_v1"


@contextmanager
def community_cache(workspace: Path, library_id: str):
    # Navigation state is independent of the source/index database. Replacing
    # that database creates a new library ID with a separate layout history.
    directory = workspace / "data" / "graph_communities"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (hashlib.sha256(library_id.encode()).hexdigest() + ".sqlite")
    conn = sqlite3.connect(path, timeout=10)
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS map_state(key TEXT PRIMARY KEY,value TEXT NOT NULL)")
        yield conn
    finally:
        conn.close()


def read_state(conn):
    row = conn.execute("SELECT value FROM map_state WHERE key=?", (_KEY,)).fetchone()
    return row[0] if row else None


def _evolve(groups, previous, threshold):
    old = previous.get("groups", {})
    slot = previous.get("next_slot", 0)
    old_for_paper = {p: group_id for group_id, group in old.items() for p in group["paper_ids"]}
    overlaps = defaultdict(dict)
    children = defaultdict(set)
    candidates = []
    for index, group in enumerate(groups):
        for paper in group["paper_ids"]:
            parent = old_for_paper.get(paper)
            if parent is not None:
                overlaps[index][parent] = overlaps[index].get(parent, 0) + 1
        for parent, count in overlaps[index].items():
            children[parent].add(index)
            union = len(old[parent]["paper_ids"]) + len(group["paper_ids"]) - count
            similarity = count / union
            if similarity >= threshold:
                candidates.append((-similarity, -count, parent, group["id"], index))

    # Disjoint partitions imply at most one qualifying match per group for a
    # threshold above 0.5. Deterministic tie-breaking also covers lower cutoffs.
    inherited, assigned = {}, set()
    for _, _, parent, _, index in sorted(candidates):
        if parent not in assigned and index not in inherited:
            assigned.add(parent)
            inherited[index] = parent

    surviving_parents = set(inherited.values())
    current, changes = {}, []
    for index, group in enumerate(groups):
        group_id = inherited.get(index)
        if group_id is None:
            group_id = group["id"]
            # A content-derived ID can coincide with an old inherited identity.
            while group_id in assigned or group_id in old:
                group_id = "community:" + hashlib.sha256((group_id + str(slot)).encode()).hexdigest()[:20]
            assigned.add(group_id)
            layout_slot = slot
            slot += 1
        else:
            layout_slot = old[group_id]["layout_slot"]
        group.update(id=group_id, layout_slot=layout_slot)
        current[group_id] = {k: group[k] for k in ("name", "paper_ids", "layout_slot")}
        parents = sorted(overlaps[index])
        if len(parents) > 1 and (index not in inherited or any(p not in surviving_parents for p in parents)):
            changes.append({"type": "merge", "from": parents, "to": [group_id]})
    for parent, indices in sorted(children.items()):
        if len(indices) > 1 and (parent not in surviving_parents or any(i not in inherited for i in indices)):
            changes.append({"type": "split", "from": [parent], "to": sorted(groups[i]["id"] for i in indices)})

    history = previous.get("history", [])
    if changes:
        changes = [{**event, "before": [old[k]["name"] for k in event["from"]],
                    "after": [current[k]["name"] for k in event["to"]]} for event in changes]
        history = [*history, {"revision": previous.get("revision", 0) + 1, "changes": changes}][-32:]
    return {"groups": current, "history": history, "next_slot": slot,
            "revision": previous.get("revision", 0) + int(current != old)}


def stable_partition(conn, token, groups, threshold=0.6):
    """Resolve the complete partition before filters or pagination are applied."""
    previous = json.loads(token) if token else {}
    originals = [dict(group) for group in groups]
    next_state = _evolve(groups, previous, threshold)
    if next_state["groups"] != previous.get("groups", {}):
        encoded = json.dumps(next_state, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        conn.execute("SAVEPOINT rw_community_map")
        try:
            if token is None:
                changed = conn.execute("INSERT OR IGNORE INTO map_state(key,value) VALUES(?,?)",
                                       (_KEY, encoded)).rowcount
            else:
                changed = conn.execute("UPDATE map_state SET value=? WHERE key=? AND value=?",
                                       (encoded, _KEY, token)).rowcount
        except BaseException:
            conn.execute("ROLLBACK TO rw_community_map")
            raise
        finally:
            conn.execute("RELEASE rw_community_map")
        if not changed:
            latest = json.loads(read_state(conn) or "{}")
            # Resolve this response against the winner without saving a stale revision.
            _evolve(originals, latest, threshold)
            return originals, latest.get("history", [])
    return groups, next_state["history"]
