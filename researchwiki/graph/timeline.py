"""Chronology of papers and the specific relations witnessed in their originals."""
from __future__ import annotations


def _item(node):
    return {k: node.get(k) for k in ("id", "name", "page_id", "year")}


def timeline(nodes, edges, scope, papers_by_source, offset, page_size):
    papers = sorted((n for n in nodes.values() if n["id"] in scope and n["type"] == "PAPER"),
                    key=lambda n: (n.get("year") or 10000, n["name"].casefold(), n["id"]))
    entries = {p["id"]: {**_item(p), "relations": []} for p in papers[offset:offset + page_size]}
    for edge in edges:
        role = edge.get("semantic")
        if (role not in {"CITES_PAPER", "PROPOSES_METHOD", "IMPROVES_METHOD", "VARIANT_OF"}
                or edge.get("verification_status") != "supported" or edge.get("trust_level") != "verified"):
            continue
        origin = edge.get("relation_origin")
        citation = role == "CITES_PAPER"
        if origin != ("reference_match" if citation else "verified_claim"):
            continue
        by_paper = {}
        for ev in edge.get("evidence_items", ()):
            paper = papers_by_source.get(ev.get("source_id"))
            if (paper not in entries or not ev.get("source_hash_verified") or not ev.get("evidence_text")
                    or not ev.get("evidence_url") or not ev.get("file_url")):
                continue
            if citation:
                if paper != edge["source"] or ev.get("citation_basis") not in {"doi", "exact_title"}:
                    continue
            elif role == "PROPOSES_METHOD" and paper != edge["source"]:
                continue
            elif not ev.get("claim_ids"):
                continue
            by_paper.setdefault(paper, []).append(ev)
        for paper, evidence in by_paper.items():
            entries[paper]["relations"].append({"id": edge["id"], "semantic": role, "label": edge["label"],
                "source": _item(nodes[edge["source"]]), "target": _item(nodes[edge["target"]]),
                "evidence_items": evidence})
    for row in entries.values():
        row["relations"].sort(key=lambda r: (r["semantic"], r["source"]["name"], r["target"]["name"], r["id"]))
    return {"items": list(entries.values()), "total": len(papers), "offset": offset, "page_size": page_size}
