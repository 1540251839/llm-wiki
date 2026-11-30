import hashlib
from contextlib import closing

import pytest

from researchwiki.app import initialize
from researchwiki.config import load_config
from researchwiki.index.database import Database
from researchwiki.qa import acquisition
from researchwiki.research.runtime import ResearchRun
from researchwiki.research.supervisor import run_analysis
from researchwiki.research.tools import ResearchTools, resolve_scope_with_origin
from test_deep_research import library


def test_named_entire_library_preserves_all_25_targets(tmp_path, monkeypatch):
    cfg = load_config(tmp_path)
    cfg.llm.update(provider="none", api_key="")
    initialize(cfg)
    titles = [f"Independent study on mechanism {i:02}" for i in range(25)]
    owners = set()
    with closing(Database(cfg.db_path)) as db:
        for title in titles:
            sid = hashlib.sha256(title.encode()).hexdigest()
            owners.add(sid)
            db.upsert_paper(sid, title, [], None, "", "", "INDEXED")

    def must_not_shortlist(*args, **kwargs):
        raise AssertionError("Named titles were truncated as an implicit whole-library scope")

    monkeypatch.setattr(ResearchTools, "discover", must_not_shortlist)
    question = "比较所列论文：" + "、".join("《" + t + "》" for t in titles)
    out = run_analysis(cfg, ResearchRun(cfg), question, coverage=True)
    assert out["research_plan"]["scope_origin"] == "named"
    assert set(out["research_plan"]["source_ids"]) == owners
    assert {p["source_id"] for p in out["research_coverage"]["papers"]} == owners


def test_history_names_selection_and_whole_library(library):
    cfg, ids = library
    with closing(Database(cfg.db_path, readonly=True)) as db:
        history = [{"question": "Independent Encoder Study 和 Restricted Benchmark Study"}]
        resolved, origin = resolve_scope_with_origin(db, "这些论文的结论？", None, history)
        assert origin == "history" and {p[0] for p in resolved.values()} == set(ids)
        assert resolve_scope_with_origin(db, "所有研究", None)[1] == "library"
        assert resolve_scope_with_origin(db, "所有研究", [])[0] == {}
        assert resolve_scope_with_origin(db, "所有研究", [])[1] == "selected"


def test_deep_planner_receives_only_authorized_wiki_aliases(library, monkeypatch):
    cfg, ids = library
    cfg.retrieval["evidence_strategy"] = "A2"  # deep-analysis tools pin A2, which plans with Wiki aliases
    with closing(Database(cfg.db_path)) as db:
        names = ["Scoped Method", "Unrelated Dataset"]
        for name, sid in zip(names, ids):
            page = db.conn.execute(
                "INSERT INTO wiki_pages(title,type,path) VALUES(?,?,?)", (name, "method", name + ".md")
            ).lastrowid
            db.conn.execute("INSERT INTO aliases(entity_id,alias) VALUES(?,?)", (page, "alias " + name))
            db.conn.execute("INSERT INTO page_sources(page_id,source_id) VALUES(?,?)", (page, sid))
        db.conn.commit()
        seen = set()

        class StopAtPlanner(Exception):
            pass

        def plan(question, **kwargs):
            seen.update(row[0] for row in kwargs["aliases"])
            raise StopAtPlanner

        monkeypatch.setattr(acquisition, "plan_question", plan)
        for scope, selected, strict, expected in [
            ("hybrid", ids[:1], True, {"alias Scoped Method"}),
            ("wiki", ids[1:], True, {"alias Unrelated Dataset"}),
            ("raw", ids, True, set()),
            ("hybrid", [], True, set()),
            ("wiki", None, True, {"alias Scoped Method", "alias Unrelated Dataset"}),
            ("hybrid", ids[:1], False, {"alias Scoped Method", "alias Unrelated Dataset"}),
        ]:
            seen.clear()
            with pytest.raises(StopAtPlanner):
                acquisition.acquire_evidence(
                    cfg, db, "q", 5, scope, source_ids=selected, source_only_terms=strict
                )
            assert seen.intersection({"alias Scoped Method", "alias Unrelated Dataset"}) == expected


def test_consecutive_followups_stop_at_a_new_topic_and_respect_current_selection(library):
    cfg, ids = library
    first, second = ids
    with closing(Database(cfg.db_path, readonly=True)) as db:

        def resolved(question, history, selection=None):
            rows, origin = resolve_scope_with_origin(
                db, question, selection, [{"question": q} for q in history]
            )
            return {sid for sid, _ in rows.values()}, origin

        chain = ["Independent Encoder Study 的模型？", "这些论文的方法如何？"]
        assert resolved("这些论文的结果？", chain) == ({first}, "history")
        assert resolved("这些论文的结果？", chain + ["另一个话题是什么？"]) == (set(), "unresolved")
        assert resolved("这些论文的结果？", []) == (set(), "unresolved")
        assert resolved("这些论文的结果？", chain + ["《Unknown study》"]) == (set(), "unresolved")
        assert resolved("这些论文的结果？", chain, [second]) == ({second}, "selected")
        assert resolved("这些论文的结果？", [], ids) == (set(ids), "selected")
        assert resolved("这篇论文的结果？", ["Independent Encoder Study 和 Restricted Benchmark Study"]) == (
            set(),
            "unresolved",
        )
