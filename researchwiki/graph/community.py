"""Paper-centred navigation derived from the current Wiki projection."""
from __future__ import annotations

import hashlib
import math
from collections import Counter, defaultdict
from functools import lru_cache
from itertools import combinations

import networkx as nx


TYPE_WEIGHTS = {"TOPIC": 0.5, "METHOD": 0.3, "DATASET": 0.2}
SEED = 42
CORE_ROLES = {"PROPOSES_METHOD", "USES_METHOD", "TESTED_ON", "TRAINED_ON", "VALIDATED_ON"}


def relation_weight(edge):
    """Navigation weights, independent of a claim's review status or probability."""
    role = edge.get("semantic")
    if edge.get("trust_level") == "derived" or edge.get("verification_status") == "contradicted":
        return 0.0
    supported = (edge.get("trust_level") == "verified"
                 and edge.get("verification_status") == "supported"
                 and any(span.get("source_hash_verified") and span.get("evidence_text")
                         for span in edge.get("evidence_items", ())))
    if supported:
        return 1.0 if role in CORE_ROLES else 0.7
    if edge.get("relation_origin") == "wiki_link" and role in {
        "REFERENCES_METHOD", "MENTIONS_DATASET", "STUDIES_TOPIC"
    }:
        return 0.4
    return 0.2


@lru_cache(maxsize=4)
def _partition(paper_ids, incidence):
    """Cache only public topology, never raw documents, quotes or verification."""
    pairs = defaultdict(float)
    for entity_type, _, owners in incidence:
        frequency = len(owners)
        if frequency < 2:
            continue
        # Smoothed IDF: a ubiquitous method contributes much less than a
        # specific one. Even a two-paper library can have a positive weight.
        idf = math.log1p((len(paper_ids) - frequency + 0.5) / (frequency + 0.5))
        weight = TYPE_WEIGHTS[entity_type] * idf
        for (left, strength_l), (right, strength_r) in combinations(owners, 2):
            pairs[left, right] += weight * strength_l * strength_r
    if not pairs:
        return (), pairs
    # Integer nodes give NetworkX a stable hash order across Python processes.
    indices = {paper_id: i for i, paper_id in enumerate(paper_ids)}
    graph = nx.Graph()
    for (left, right), weight in sorted(pairs.items()):
        graph.add_edge(indices[left], indices[right], weight=weight)
    partition = nx.community.louvain_communities(graph, weight="weight", seed=SEED)
    groups = [tuple(sorted(paper_ids[i] for i in members)) for members in partition if len(members) > 1]
    return tuple(sorted(groups)), pairs


class PaperKnowledge:
    """Read-only incidence between real paper and knowledge page IDs."""

    def __init__(self, nodes, edges):
        self.nodes = {node["id"]: node for node in nodes}
        self.entities = {node["id"]: set() for node in nodes if node["type"] == "PAPER"}
        owners = defaultdict(dict)
        for edge in edges:
            left, right = edge["source"], edge["target"]
            if right in self.entities:
                left, right = right, left
            strength = relation_weight(edge)
            if strength and left in self.entities and self.nodes[right]["type"] in TYPE_WEIGHTS:
                self.entities[left].add(right)
                owners[right][left] = max(owners[right].get(left, 0.0), strength)
        incidence = tuple(sorted((self.nodes[entity]["type"], entity, tuple(sorted(papers.items())))
                                 for entity, papers in owners.items()))
        self.groups, self.scores = _partition(tuple(sorted(self.entities)), incidence)

    def item(self, node_id):
        node = self.nodes[node_id]
        return {key: node[key] for key in ("id", "name", "type", "page_id")}

    def ordered_entities(self, entity_ids):
        return sorted(entity_ids, key=lambda e: (-TYPE_WEIGHTS[self.nodes[e]["type"]],
                                                  self.nodes[e]["name"].casefold(), e))

    def members(self, paper_ids):
        ids = set(paper_ids)
        for paper_id in paper_ids:
            ids.update(self.entities[paper_id])
        return ids

    def communities(self):
        groups = []
        for papers in self.groups:
            counts = Counter(entity for paper in papers for entity in self.entities[paper])
            shared = self.ordered_entities(entity for entity, count in counts.items() if count > 1)
            ranked = sorted(shared, key=lambda e: -counts[e])
            # Prefer shared Topic labels. In their absence use the actual
            # representative method/dataset, never an invented category.
            topics = [e for e in ranked if self.nodes[e]["type"] == "TOPIC"]
            labels = list(dict.fromkeys(self.nodes[e]["name"] for e in (topics or ranked)))
            members = self.members(papers)
            groups.append({
                "id": "community:" + hashlib.sha256("\n".join(papers).encode()).hexdigest()[:20],
                "name": " · ".join(labels[:2]), "paper_ids": list(papers), "node_ids": sorted(members),
                "paper_count": len(papers), "node_count": len(members), "shared_entity_count": len(ranked),
                "representative_entities": [dict(self.item(e), paper_count=counts[e]) for e in ranked[:8]],
                "basis": "weighted_paper_projection_louvain", "verification_status": "navigation_only",
            })
        return sorted(groups, key=lambda g: (-g["paper_count"], g["name"], g["id"]))

    def shared(self, left, right):
        shared = self.entities[left] & self.entities[right]
        return [self.item(e) for e in self.ordered_entities(shared)]

    def related(self, paper_id, limit=20, *, scope=None):
        peers = []
        for (left, right), score in self.scores.items():
            if paper_id in (left, right):
                peer = right if paper_id == left else left
                if scope is None or peer in scope:
                    peers.append((peer, score))
        result = []
        for peer, score in sorted(peers, key=lambda p: (-p[1], p[0]))[:limit]:
            node = self.nodes[peer]
            result.append({"paper_id": peer, "name": node["name"], "page_id": node["page_id"],
                           "year": node.get("year"), "score": round(score, 8),
                           "shared_entities": self.shared(paper_id, peer),
                           "verification_status": "navigation_only"})
        return result

    def derived_edges(self, visible):
        for (left, right), score in sorted(self.scores.items()):
            if left not in visible or right not in visible:
                continue
            yield {
                "id": "shared:" + hashlib.sha256(f"{left}|{right}".encode()).hexdigest()[:20],
                "source": left, "target": right, "semantic": "SHARES_KNOWLEDGE",
                "relation": "SHARES_KNOWLEDGE", "label": "共享研究知识", "trust_level": "derived",
                "verification_status": "navigation_only", "relation_origin": "shared_knowledge",
                "score": round(score, 8), "shared_entities": self.shared(left, right),
                "claim_ids": [], "evidence_items": [], "evidence_refs": [],
            }
