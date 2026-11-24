"""Compare Wiki associations by identity across the selected papers."""
from collections import defaultdict


def compare_papers(knowledge, paper_ids):
    owners = defaultdict(list)
    for paper_id in paper_ids:
        for entity in knowledge.entities[paper_id]:
            owners[entity].append(paper_id)
    shared, partial = [], []
    unique = {paper: [] for paper in paper_ids}
    for entity in knowledge.ordered_entities(owners):
        item = dict(knowledge.item(entity), paper_ids=owners[entity])
        if len(owners[entity]) == len(paper_ids):
            shared.append(item)
        elif len(owners[entity]) == 1:
            unique[owners[entity][0]].append(item)
        else:
            partial.append(item)
    return {"paper_ids": list(paper_ids), "shared": shared, "unique": unique,
            "partial": partial, "verification_status": "navigation_only"}
