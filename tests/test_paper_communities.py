"""Community navigation uses canonical associations, independent of the view cap."""
import random

from fastapi.testclient import TestClient

from researchwiki.config import load_config
from researchwiki.graph.community import PaperKnowledge
from researchwiki.index.database import Database
from researchwiki.web import create_app


def research_map():
    nodes = []
    for kind, names in (("PAPER", ("H1", "H2", "S1", "S2", "Solo")),
                        ("TOPIC", ("Hate detection", "Sentiment")),
                        ("METHOD", ("Encoder", "Rationale")), ("DATASET", ("Treebank",))):
        for name in names:
            nodes.append({"id": name, "name": name, "type": kind, "page_id": len(nodes) + 1})
    associations = {
        "H1": ["Hate detection", "Encoder", "Rationale"], "H2": ["Hate detection", "Encoder"],
        "S1": ["Sentiment", "Treebank", "Encoder"], "S2": ["Sentiment", "Treebank", "Encoder"],
    }
    edges = [{"source": p, "target": entity} for p, entities in associations.items() for entity in entities]
    return nodes, edges


def test_deterministic_louvain_idf_dedup_and_isolate():
    nodes, edges = research_map()
    graph = PaperKnowledge(nodes, edges)
    groups = graph.communities()
    assert {tuple(g["paper_ids"]) for g in groups} == {("H1", "H2"), ("S1", "S2")}
    assert {g["name"] for g in groups} == {"Hate detection", "Sentiment"}
    assert not graph.related("Solo")
    first, *others = graph.related("H1")
    assert first["paper_id"] == "H2"
    assert first["score"] > max(item["score"] for item in others)
    assert {item["id"] for item in first["shared_entities"]} == {"Hate detection", "Encoder"}
    shared = list(graph.derived_edges({"H1", "H2"}))
    assert len(shared) == 1
    assert shared[0]["shared_entities"] == first["shared_entities"]
    assert shared[0]["verification_status"] == "navigation_only" and not shared[0]["claim_ids"]
    edges += [edges[0], {"source": "Hate detection", "target": "H1"}]
    random.Random(2).shuffle(edges)
    assert PaperKnowledge(list(reversed(nodes)), edges).communities() == groups
    assert PaperKnowledge(nodes, edges).related("H1") == graph.related("H1")
    assert not PaperKnowledge(nodes, []).communities()


def test_graph_scopes_and_comparison_use_full_library(tmp_path):
    nodes, edges = research_map()
    config = load_config(tmp_path)
    db = Database(config.db_path)
    years = {"H1": 2018, "H2": 2021, "S1": 2013, "S2": 2014}
    ids = {}
    for node in nodes:
        name, kind = node["name"], node["type"].lower()
        path = tmp_path / "wiki" / (kind + "s") / (name + ".md")
        path.parent.mkdir(parents=True, exist_ok=True)
        content = f"---\ntitle: {name}\ntype: {kind}\nyear: {years.get(name, 'null')}\n---\n"
        path.write_text(content)
        pk = db.conn.execute("INSERT INTO wiki_pages(title,type,path) VALUES(?,?,?)",
                             (name, kind, str(path))).lastrowid
        ids[name] = pk
        db.conn.execute("INSERT INTO chunks(page_id,content) VALUES(?,?)", (pk, content))
    db.conn.executemany("INSERT INTO links VALUES(?,?,'LINKS_TO')",
                        [(ids[e["source"]], ids[e["target"]]) for e in edges])
    db.conn.commit()
    db.close()
    with TestClient(create_app(tmp_path)) as client:
        url = "/api/graph/research"

        def view(**params):
            response = client.get(url, params={"center": "__all__", **params})
            assert response.status_code == 200, response.text
            return response.json()

        limited = view(limit=1)
        assert len(limited["nodes"]) == 1 and len(limited["paper_catalog"]) == 5
        assert {group["name"] for group in limited["communities"]} == {"Hate detection", "Sentiment"}
        catalog = {p["name"]: p["id"] for p in limited["paper_catalog"]}
        assert limited["ungrouped_paper_ids"] == [catalog["Solo"]]
        assert next(p for p in limited["paper_catalog"] if p["name"] == "Solo")["year"] is None
        selected = next(g for g in limited["communities"] if g["name"] == "Hate detection")
        focused = view(community=selected["id"], include_derived=True)
        assert {node["name"] for node in focused["nodes"]} == {
            "H1", "H2", "Hate detection", "Encoder", "Rationale"}
        assert focused["trust_counts"]["derived"] == 1
        assert view(community="__unclassified__")["nodes"][0]["name"] == "Solo"
        by_year = view(year_min=2021, year_max=2021)
        assert {n["name"] for n in by_year["nodes"]} == {"H2", "Hate detection", "Encoder"}
        assert not view(community=selected["id"], year_max=2014)["nodes"]
        topic = next(g for g in limited["topic_groups"] if g["name"] == "Sentiment")
        assert len([n for n in view(topic=topic["id"])["nodes"] if n["type"] == "PAPER"]) == 2
        assert not view(community=selected["id"], topic=topic["id"])["nodes"]
        local = view(center="page:" + str(ids["H1"]), depth=1, include_derived=True)
        assert local["center"] == catalog["H1"] and local["related_papers"][0]["paper_id"] == catalog["H2"]
        assert catalog["H2"] not in {n["id"] for n in local["nodes"]}
        deeper = view(center=catalog["H1"], depth=2)
        assert catalog["H2"] in {n["id"] for n in deeper["nodes"]}
        papers = ",".join(catalog[k] for k in ("H1", "H2", "S1"))
        compared = view(papers=papers, compare=True, limit=2)
        comparison = compared["comparison"]
        assert [e["name"] for e in comparison["shared"]] == ["Encoder"]
        assert [e["name"] for e in comparison["partial"]] == ["Hate detection"]
        assert [e["name"] for e in comparison["unique"][catalog["H1"]]] == ["Rationale"]
        assert limited["graph_revision"] == compared["graph_revision"]
        for params, code in [({"community": "missing"}, 404), ({"center": "page:99999"}, 404),
                             ({"compare": True, "papers": catalog["H2"]}, 422),
                             ({"papers": "unknown"}, 404), ({"year_min": 2020, "year_max": 1900}, 422)]:
            assert client.get(url, params=params).status_code == code


def test_truncated_overview_keeps_communities_and_full_paper_counts():
    from researchwiki.graph.navigation import reading_view

    nodes, associations = research_map()
    edges = [dict(e, id=str(i), trust_level="extracted") for i, e in enumerate(associations)]
    def read(center="__all__", limit=4):
        return reading_view(nodes, edges, [], center=center, depth=2, limit=limit, community="",
                            topic="", paper_ids=(), year_min=None, year_max=None,
                            compare=False, include_derived=False)
    overview = read()
    assert overview["scope_nodes"] == len(nodes)
    for group in overview["communities"]:
        assert set(group["visible_node_ids"]).intersection(group["paper_ids"])
        assert set(group["visible_node_ids"]).intersection(e["id"] for e in group["representative_entities"])
    local = {node["id"]: node for node in read("H1", 50)["nodes"]}
    assert local["H1"]["hop"] == 0 and local["S1"]["hop"] == 2
    assert local["Encoder"]["linked_paper_count"] == 4
