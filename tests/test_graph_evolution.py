"""The community history and evidence chronology share the active graph's definitions."""
import json

import pytest
from fastapi.testclient import TestClient

from researchwiki.verification.claims import VERIFIER_VERSION
from researchwiki.graph.community import PaperKnowledge
from researchwiki.graph.lineage import community_cache, read_state, stable_partition
from researchwiki.web import create_app
from test_graph_frontend import run_graph_js
from test_source_grounded_relations import library


def test_pair_weights_use_both_roles_and_only_the_strongest_live_association():
    nodes = [{"id": i, "type": "PAPER", "name": i, "page_id": n} for n, i in enumerate("ABCDE")]
    nodes.append({"id": "M", "type": "METHOD", "name": "M", "page_id": 11})
    def role(i, semantic, verified=False, origin="wiki_link"):
        return {"source": i, "target": "M", "semantic": semantic, "relation_origin": origin,
                "trust_level": "verified" if verified else "extracted",
                "verification_status": "supported" if verified else "pending_review",
                "evidence_items": [{"source_hash_verified": True, "evidence_text": "source"}] if verified else []}
    edges = [role("A", "USES_METHOD", True), role("B", "REFERENCES_METHOD"),
             role("C", "REFERENCES_METHOD"), role("D", "COMPARES_METHOD", True),
             role("E", "EXTRACTED_ASSOCIATION", origin="compiler_manifest"),
             role("A", "REFERENCES_METHOD")]
    base = PaperKnowledge(nodes, [role(x, "USES_METHOD", True) for x in "ABCDE"]).scores["A", "B"]
    scores = PaperKnowledge(nodes, edges).scores
    assert scores["B", "C"] == pytest.approx(base * 0.16)
    assert scores["A", "D"] == pytest.approx(base * 0.70)
    assert scores["A", "E"] == pytest.approx(base * 0.20)
    edges[0]["evidence_items"][0]["source_hash_verified"] = False
    assert PaperKnowledge(nodes, edges).scores["A", "D"] == pytest.approx(base * 0.4 * 0.7)


def group(name, ids):
    return {"id": "community:" + ids, "name": name, "paper_ids": list(ids)}


def test_lineage_survives_restart_and_records_split_merge_without_stale_writes(tmp_path):
    with community_cache(tmp_path, "test-library") as conn:
        initial, _ = stable_partition(conn, None, [group("架构", "abcd"), group("语料", "efg")])
        first, second = [g["id"] for g in initial]
        original = read_state(conn)
    with community_cache(tmp_path, "test-library") as conn:
        after, _ = stable_partition(conn, original, [group("语料", "efgh"), group("架构", "abcd")])
        assert [(g["id"], g["layout_slot"]) for g in after] == [(second, 1), (first, 0)]
        before_split = read_state(conn)
        split, history = stable_partition(conn, before_split,
                                          [group("分支一", "ab"), group("分支二", "cd"), group("语料", "efgh")])
        assert split[0]["id"] != first and split[0]["layout_slot"] == 2
        assert history[-1]["changes"] == [{"type": "split", "from": [first],
            "to": sorted([split[0]["id"], split[1]["id"]]), "before": ["架构"], "after": ["分支一", "分支二"]}]
        after_split = read_state(conn)
        stable_partition(conn, original, [group("过期请求", "abcd"), group("语料", "efg")])
        assert read_state(conn) == after_split
        merged, history = stable_partition(conn, after_split, [group("整合", "abcd"), group("语料", "efgh")])
        assert history[-1]["changes"][0]["type"] == "merge"
        assert merged[-1]["id"] == second
        # An unchanged re-read does not create a revision or append another event.
        before = read_state(conn)
        stable_partition(conn, before, [group("整合", "abcd"), group("语料", "efgh")])
        assert read_state(conn) == before



def test_timeline_locates_originals_and_dates_the_witness_not_the_technology(library, tmp_path):
    db, page, _, wiki = library
    old = "A Precise Benchmark Study"
    page("paper", old, "Title: " + old + "\nAbstract\n", "year: 2017\n")
    content = "Title: Later Paper\nNewModel extends OldModel.\nReferences\n[1] Author (2017). " + old + "."
    author, sha, raw = page("paper", "Later Paper", content, "year: 2022\n")
    page("paper", "Undated Research", "Title: Undated Research\nAbstract\n")
    for name in ("NewModel", "OldModel"):
        method, _, _ = page("method", name)
        db.conn.execute("INSERT INTO links VALUES(?,?,?)", (author, method, "LINKS_TO"))
    db.conn.commit()
    quote = "NewModel extends OldModel."
    start = content.index(quote)
    claim = {"claim_id": "variant-claim", "source_id": sha, "statement": quote,
             "verification": {"status": "supported", "method": "deterministic_extractive",
                              "verifier_version": VERIFIER_VERSION, "context_integrity": "complete"}, "entities": [{"type": "method", "name": x}
                for x in ("NewModel", "OldModel")],
             "evidence": {"page_number": 1, "char_start": start, "char_end": start+len(quote), "quote": quote}}
    (wiki/"manifest.json").write_text(json.dumps({"pages":[{"type":"paper","sources":[sha],"claims":[claim]}]}))
    with TestClient(create_app(tmp_path)) as client:
        def view(**filters):
            resp = client.get("/api/graph/research", params={"timeline_offset":0,"center":"__all__","limit":1,**filters})
            assert resp.status_code == 200
            return resp.json()["timeline"]
        timeline = view()
        assert [p["year"] for p in timeline["items"]] == [2017, 2022, None]
        assert timeline["total"] == 3 and view(timeline_offset=2)["items"][0]["year"] is None
        current, = view(year_min=2020)["items"]
        assert {e["semantic"] for e in current["relations"]} == {"CITES_PAPER","IMPROVES_METHOD"}
        for item in current["relations"]:
            ev, = item["evidence_items"]
            assert ev["source_id"] == sha and ev["evidence_url"].startswith("/api/documents/"+sha+"/evidence?")
            assert content[ev["char_start"]:ev["char_end"]] == ev["evidence_text"]
        assert timeline["items"][0]["relations"] == []
        raw.write_text("replacement")
        assert not view(year_min=2020)["items"][0]["relations"]


def test_timeline_ui_scope_paging_and_explicit_evidence(run_graph_js):
    run_graph_js(r"""
vm.runInContext(fs.readFileSync(require('path').join(require('path').dirname(process.argv[1]),'graph-timeline.js'),'utf8'),sandbox);
const sha='b'.repeat(64), ev={source_id:sha,page_number:3,char_start:5,char_end:10,
  evidence_text:'quote',source_hash_verified:true,claim_ids:['c'],file_url:'/api/documents/'+sha+'/file'};
response={...payload,timeline:{offset:0,page_size:24,total:32,items:[{...nodes[0],page_id:8,year:2019,
  relations:[{semantic:'IMPROVES_METHOD',label:'改进方法',source:{name:'New',page_id:7},target:{name:'Old',page_id:9},evidence_items:[ev]}]}]}};
await sandbox.loadGraph('__all__',{mode:'timeline',yearMin:'2018',community:'c'});
assert(requests.some(s=>s.includes('timeline_offset=0')&&s.includes('year_min=2018')&&s.includes('community=c')));
assert(element('#graph-workbench').classList.contains('timeline-active'));
const html=element('#graph-timeline').innerHTML;
assert(html.includes('2019')&&html.includes('改进方法')&&html.includes('data-timeline-wiki="9"'));
assert(html.includes('/evidence?page=3&amp;start=5&amp;end=10')&&html.includes('data-time-offset="24"'));
await sandbox.loadGraph('__all__');
assert(!element('#graph-workbench').classList.contains('timeline-active'));
""")


def test_slot_color_and_surviving_positions_at_visible_limit(run_graph_js):
    run_graph_js(r"""
const [paper,method,data]=nodes;
const other={id:'other',type:'PAPER',name:'第二篇',page_id:44},extra={id:'extra',type:'DATASET',name:'新增实体',page_id:45};
const first={id:'stable',name:'社区一',paper_ids:[paper.id],node_ids:[paper.id,method.id],layout_slot:4};
const second={id:'other-group',name:'社区二',paper_ids:[other.id],node_ids:[other.id,data.id],layout_slot:0};
response={...payload,nodes:[paper,method,other,data],communities:[first,second],edges:[]};
await sandbox.loadGraph('__all__');
const g=state.graph,mark=sandbox.graphCommunityColor(first.id),point=g.positions.get(paper.id);
point.x+=40;point.y+=50;g.pinned.add(paper.id);
response={...response,nodes:[paper,method,other,extra],communities:[
  {...second,node_ids:[other.id,extra.id]},first]};
await sandbox.loadGraph('__all__');
const now=g.positions.get(paper.id);
assert.equal(sandbox.graphCommunityColor(first.id),mark);
assert.equal(now.x,point.x);assert.equal(now.y,point.y);
assert(g.pinned.has(paper.id));
""")


def test_paper_transfers_between_continuing_groups_do_not_claim_split_or_merge(tmp_path):
    with community_cache(tmp_path, "test-library") as conn:
        before, _ = stable_partition(conn, None, [group("甲", "abcde"), group("乙", "fghij")])
        after, history = stable_partition(conn, read_state(conn),
                                          [group("甲", "abcdf"), group("乙", "eghij")])
        assert [g["id"] for g in before] == [g["id"] for g in after]
        assert history == []



def test_scoped_api_refresh_matches_full_membership_before_applying_view_limit(library, tmp_path):
    db, page, _, _ = library
    method, _, _ = page("method", "Graph Models")
    def add(title, year):
        pk, _, _ = page("paper", title, "Title: " + title, f"year: {year}\n")
        db.conn.execute("INSERT INTO links VALUES(?,?,?)", (pk, method, "LINKS_TO"))
        db.conn.commit()
    add("Paper A", 2018)
    add("Paper B", 2020)
    with TestClient(create_app(tmp_path)) as client:
        def read(**params):
            response = client.get("/api/graph/research", params={"center": "__all__", "limit": 1, **params})
            assert response.status_code == 200
            return response.json()
        first, = read()["communities"]
        add("Paper C", 2023)
        result = read(community=first["id"], year_min=2023, timeline_offset=0)
        current, = result["communities"]
        assert len(result["nodes"]) == 1 and result["timeline"]["total"] == 1
        assert current["id"] == first["id"] and current["layout_slot"] == first["layout_slot"]
        assert current["paper_count"] == 3 and read()["communities"][0]["paper_count"] == 3
