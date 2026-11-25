"""Scope and paginate a single research graph for different reading views."""
from __future__ import annotations

import hashlib
from collections import Counter, defaultdict

from .community import PaperKnowledge
from .comparison import compare_papers
from .timeline import timeline


class GraphScopeError(ValueError):
    pass


class UnknownGraphObject(GraphScopeError):
    pass


def _group_members(groups, group_id, ungrouped):
    if group_id == "__unclassified__":
        return ungrouped
    for group in groups:
        if group["id"] == group_id:
            return set(group["node_ids"])
    raise UnknownGraphObject("所选图谱分组已失效，请刷新图谱。")


def _distances(edges, center, scope, depth):
    if center not in scope:
        return {}
    adjacency = defaultdict(set)
    for edge in edges:
        source, target = edge["source"], edge["target"]
        if source in scope and target in scope:
            adjacency[source].add(target)
            adjacency[target].add(source)
    distances = {center: 0}
    frontier = {center}
    for hop in range(1, depth + 1):
        frontier = {peer for node in frontier for peer in adjacency[node] if peer not in distances}
        distances.update(dict.fromkeys(frontier, hop))
    return distances


def _overview_order(knowledge, groups, scope, frequency):
    """Give each community a paper and a representative before filling the overview."""
    priority = {}
    for group in groups:
        anchor = next((p for p in group["paper_ids"] if p in scope), None)
        if anchor:
            priority.setdefault(anchor, 0)
            for entity in group["representative_entities"]:
                if entity["id"] in scope:
                    priority.setdefault(entity["id"], 1)
                    break
    def rank(node_id):
        node = knowledge.nodes[node_id]
        tier = priority.get(node_id, 2 if node["type"] == "PAPER" else 3)
        return tier, -frequency[node_id], node["name"].casefold(), node_id
    return sorted(scope, key=rank)


def reading_view(nodes, edges, topic_groups, *, center, depth, limit, community, topic,
                 paper_ids, year_min, year_max, compare, include_derived, resolve_groups=None,
                 timeline_offset=None, papers_by_source=None):
    knowledge = PaperKnowledge(nodes, edges)
    by_id = knowledge.nodes
    paper_counts = Counter(entity for entities in knowledge.entities.values() for entity in entities)
    paper_pairs = set(knowledge.scores)
    paper_pairs.update(tuple(sorted((e["source"], e["target"]))) for e in edges
                       if e["source"] in knowledge.entities and e["target"] in knowledge.entities
                       and e["source"] != e["target"])
    for left, right in paper_pairs:
        paper_counts.update((left, right))
    groups = knowledge.communities()
    history = []
    if resolve_groups and knowledge.entities:
        groups, history = resolve_groups(groups)
    ungrouped = set(knowledge.entities).difference(p for group in groups for p in group["paper_ids"])
    scope = set(by_id)
    paper_ids = tuple(dict.fromkeys(paper_ids))
    if len(paper_ids) > 12 or (compare and len(paper_ids) < 2):
        raise GraphScopeError("请选择最多 12 篇论文，比较视图至少需要两篇不同的论文。")
    if any(p not in knowledge.entities for p in paper_ids):
        raise UnknownGraphObject("选中的论文已不在当前图谱中，请刷新图谱。")
    if year_min is not None and year_max is not None and year_min > year_max:
        raise GraphScopeError("起始年份应早于或等于结束年份。")
    if community:
        scope &= _group_members(groups, community, knowledge.members(ungrouped))
    if topic:
        topic_members = {node for group in topic_groups for node in group["node_ids"]}
        scope &= _group_members(topic_groups, topic, set(by_id) - topic_members)
    if community and topic:
        # An entity (e.g. a ubiquitous encoder) may occur in both groups via
        # different papers. Keep it only if a paper survives both filters.
        scope &= knowledge.members(scope.intersection(knowledge.entities))
    if year_min is not None or year_max is not None:
        papers_in_range = [p for p in knowledge.entities if p in scope and by_id[p].get("year") is not None
                           and (year_min is None or year_min <= by_id[p]["year"])
                           and (year_max is None or year_max >= by_id[p]["year"])]
        scope &= knowledge.members(papers_in_range)
    if paper_ids:
        if compare and not set(paper_ids).issubset(scope):
            raise GraphScopeError("比较的论文超出当前筛选范围。")
        scope &= knowledge.members([p for p in paper_ids if p in scope])

    if center and center.startswith("page:"):
        page_id = center.removeprefix("page:")
        center = next((n["id"] for n in nodes if str(n["page_id"]) == page_id), "")
        if not center:
            raise UnknownGraphObject("该 Wiki 页面已不在当前图谱中。")
    if center != "__all__" and center not in by_id:
        degree = Counter(node for edge in edges for node in (edge["source"], edge["target"]))
        anchors = [n for n in nodes if n["id"] in scope]
        preferred = [n for n in anchors if n["type"] == "PAPER"]
        anchor = max(preferred or anchors, key=lambda n: degree[n["id"]], default=None)
        center = anchor["id"] if anchor else ""
    cap = max(1, min(500, limit))
    distances = {}
    if center == "__all__":
        ordered = [n for n in nodes if n["id"] in scope]
        if paper_ids:
            priority = {p: i for i, p in enumerate(paper_ids)}
            ordered.sort(key=lambda n: priority.get(n["id"], len(priority)))
        elif len(scope) > cap:
            ordered = [by_id[node_id] for node_id in _overview_order(knowledge, groups, scope, paper_counts)]
    else:
        distances = _distances(edges, center, scope, max(1, min(2, depth)))
        scope = set(distances)
        ordered = sorted((by_id[node] for node in scope), key=lambda n: (
            distances[n["id"]], n["type"], n["name"].casefold(), n["id"]))
    visible_nodes = [dict(n, linked_paper_count=paper_counts[n["id"]]) for n in ordered[:cap]]
    for node in visible_nodes:
        if node["id"] in distances:
            node["hop"] = distances[node["id"]]
    visible = {n["id"] for n in visible_nodes}
    scoped_edges = [e for e in edges if e["source"] in scope and e["target"] in scope]
    visible_edges = [e for e in scoped_edges if e["source"] in visible and e["target"] in visible]
    counts = Counter(e["trust_level"] for e in edges)
    scope_edge_count = len(scoped_edges)
    if include_derived and knowledge.scores:
        visible_edges.extend(knowledge.derived_edges(visible))
        counts["derived"] = len(knowledge.scores)
        scope_edge_count += sum(a in scope and b in scope for a, b in knowledge.scores)
    for group in [*groups, *topic_groups]:
        members = sorted(visible.intersection(group["node_ids"]))
        group.update(visible_node_ids=members, visible_node_count=len(members))
    # The layout revision changes when the displayed topology changes; evidence
    # and paper text are intentionally never stored in browser layout keys.
    topology = "\n".join(sorted(by_id) + sorted(e["id"] for e in edges))
    paper_catalog = [{k: by_id[p].get(k) for k in ("id", "name", "page_id", "year")}
                     for p in sorted(knowledge.entities, key=lambda p: (by_id[p]["name"].casefold(), p))]
    result = {
        "nodes": visible_nodes, "edges": visible_edges, "center": center,
        "stats": {"nodes": len(nodes), "edges": sum(counts.values())},
        "all_nodes": len(nodes), "all_edges": sum(counts.values()),
        "visible_nodes": len(visible_nodes), "scope_nodes": len(scope), "scope_edges": scope_edge_count,
        "node_types": dict(Counter(n["type"] for n in visible_nodes)),
        "trust_counts": dict(Counter(e["trust_level"] for e in visible_edges)), "all_trust_counts": dict(counts),
        "topic_groups": topic_groups, "topic_grouping": "overlapping_navigation_not_taxonomy",
        "communities": groups, "community_history": history,
        "ungrouped_paper_ids": sorted(ungrouped), "paper_catalog": paper_catalog,
        "related_papers": knowledge.related(center) if center in knowledge.entities else [],
        "graph_revision": hashlib.sha256(topology.encode()).hexdigest()[:20],
    }
    if timeline_offset is not None:
        result["timeline"] = timeline(by_id, edges, scope, papers_by_source or {}, timeline_offset, 24)
    if compare:
        result["comparison"] = compare_papers(knowledge, paper_ids)
    return result
