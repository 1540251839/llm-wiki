"""Separate shared-knowledge navigation, verified citations and the paper chronology."""
from collections import Counter

from researchwiki.graph.community import PaperKnowledge
from researchwiki.graph.navigation import _overview_nodes, reading_view
from researchwiki.graph.timeline import timeline


def node(key, kind, year=None):
    return {"id": key, "type": kind, "name": key, "page_id": key, "year": year}


def edge(left, role, right, evidence=()):
    verified = bool(evidence)
    return {"id": f"{left}-{role}-{right}", "source": left, "target": right,
            "label": role, "semantic": role, "trust_level": "verified" if verified else "extracted",
            "verification_status": "supported" if verified else "pending_review",
            "relation_origin": ("reference_match" if role == "CITES_PAPER" else "verified_claim")
                               if verified else "wiki_link",
            "evidence_items": list(evidence)}


def citation(source):
    return {"source_id": source, "source_hash_verified": True, "citation_basis": "exact_title",
            "evidence_url": "/evidence", "file_url": "/file", "evidence_text": "original reference"}


def read(nodes, edges, **filters):
    opts = dict(center="__all__", depth=1, limit=200, community=None, topic=None, paper_ids=[],
                year_min=None, year_max=None, compare=False, include_derived=False)
    return reading_view(nodes, edges, [], **(opts | filters))


def test_global_overview_keeps_papers_and_representative_types_but_full_view_can_expand():
    nodes = [node("First", "PAPER"), node("Isolated", "PAPER"), node("Corpus", "DATASET"),
             node("Task", "TOPIC")] + [node(f"Method-{n:02d}", "METHOD") for n in range(40)]
    edges = [edge("First", "EXTRACTED_ASSOCIATION", n["id"]) for n in nodes[2:]]
    edges.append(edge("First", "PROPOSES_METHOD", "Method-39", [citation("First")]))
    overview = read(nodes, edges, overview=True)
    assert {n["id"] for n in overview["nodes"]} == {"First", "Isolated", "Corpus", "Task", "Method-39"}
    assert overview["scope_nodes"] == len(nodes)
    assert read(nodes, edges)["visible_nodes"] == len(nodes)
    assert read(nodes, edges, center="First", overview=True)["visible_nodes"] == len(nodes) - 1


def test_paper_neighbors_respect_scope_direction_and_distinguish_shared_entities_from_citation():
    nodes = [node("Source", "PAPER", 2022), node("Earlier", "PAPER", 2017), node("Later", "PAPER", 2024),
             node("Peer", "PAPER", 2022), node("Architecture", "METHOD"), node("Topic", "TOPIC")]
    edges = [edge(p, "REFERENCES_METHOD", "Architecture") for p in ("Source", "Earlier", "Peer")]
    edges += [edge(p, "STUDIES_TOPIC", "Topic") for p in ("Source", "Later")]
    edges += [edge("Source", "CITES_PAPER", "Earlier", [citation("Source")]),
              edge("Later", "CITES_PAPER", "Source", [citation("Later")]),
              edge("Source", "CITES_PAPER", "Peer", [dict(citation("Source"), source_hash_verified=False)])]
    groups = read(nodes, edges, center="Source")["related_paper_groups"]
    ids = lambda rows: {p["paper_id"] for p in rows}
    assert ids(groups["references"]) == {"Earlier"} and ids(groups["cited_by"]) == {"Later"}
    assert ids(groups["method"]) == {"Peer", "Earlier"} and ids(groups["topic"]) == {"Later"}
    assert groups["dataset"] == [] and all(p["verification_status"] == "navigation_only" for p in groups["related"])
    scoped = read(nodes, edges, center="Source", year_min=2020)["related_paper_groups"]
    assert scoped["references"] == [] and ids(scoped["method"]) == {"Peer"}
    excluded = read(nodes, edges, center="Source", year_min=2024)
    assert excluded["nodes"] == [] and excluded["related_paper_groups"] == {}


def test_chronology_requires_a_witness_for_proposals_and_reserves_inheritance_for_explicit_relations():
    nodes = {n["id"]: n for n in [node("Paper", "PAPER", 2020), node("Undated", "PAPER"),
                                    node("Model", "METHOD"), node("Base", "METHOD")]}
    ev = dict(citation("s"), claim_ids=["c"])
    edges = [edge("Paper", "PROPOSES_METHOD", "Model", [ev]),
             edge("Undated", "PROPOSES_METHOD", "Base", [ev]),
             edge("Model", "BASED_ON", "Base", [ev]),
             edge("Model", "HAS_COMPONENT", "Base", [ev])]
    current, unknown = timeline(nodes, edges, set(nodes), {"s": "Paper"}, 0, 24)["items"]
    assert [(r["semantic"], r["target"]["id"]) for r in current["relations"]] == [("PROPOSES_METHOD", "Model")]
    assert unknown["year"] is None and unknown["relations"] == []


def test_overview_keeps_cross_community_methods_even_when_not_a_local_representative():
    nodes = [node("P", "PAPER"), node("Q", "PAPER"), node("Z Bridge", "METHOD")]
    nodes.extend(node(f"{p} Method-{i:02}", "METHOD") for p in ("P", "Q") for i in range(20))
    edges = [edge(p, "REFERENCES_METHOD", n["id"]) for p in ("P", "Q") for n in nodes
             if n["type"] == "METHOD" and (n["id"].startswith(p) or n["id"] == "Z Bridge")]
    knowledge = PaperKnowledge(nodes, edges)
    groups = [{"paper_ids": [p], "node_ids": sorted(knowledge.members([p])), "representative_entities": []}
              for p in ("P", "Q")]
    freq = Counter({"P Method-00": 5, "Q Method-00": 4, "Z Bridge": 2})
    visible = _overview_nodes(knowledge, groups, set(knowledge.nodes), freq, edges)
    assert visible == {"P", "Q", "P Method-00", "Q Method-00", "Z Bridge"}
