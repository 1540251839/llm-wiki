import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from researchwiki.config import load_config
from researchwiki.index.database import Database
from researchwiki.llm.client import LLMClient
from researchwiki.research import supervisor
from researchwiki.research.researcher import investigate
from researchwiki.research.runtime import BudgetExceeded, ResearchClient, ResearchRun
from researchwiki.research.tools import ResearchTools, resolve_scope
from test_deep_research import library


def test_workspace_budget_applies_on_normal_deep_run_construction(tmp_path):
    path = tmp_path / "config.yaml"
    assert ResearchRun(load_config(tmp_path)).max_tokens is None
    path.write_text("qa:\n  research_max_tokens: 42000\n")
    cfg = load_config(tmp_path)
    assert ResearchRun(cfg).max_tokens == 42000
    assert ResearchRun(cfg, max_tokens=26000).max_tokens == 26000
    path.write_text("qa:\n  research_max_tokens: false\n")
    with pytest.raises(ValueError, match="research_max_tokens"):
        load_config(tmp_path)


def test_concurrent_reservation_and_transport_accounting(tmp_path, monkeypatch):
    cfg = load_config(tmp_path)
    run = ResearchRun(cfg, max_tokens=1200)
    entered, release = threading.Event(), threading.Event()

    def respond(client, system, user, **options):
        assert options["max_output_tokens"] == 800 - 258
        entered.set()
        assert release.wait(5)
        return "response without provider usage"

    monkeypatch.setattr(LLMClient, "generate", respond)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(ResearchClient(cfg, run, "research").generate, "s", "q")
        try:
            assert entered.wait(5)
            with pytest.raises(BudgetExceeded):
                ResearchClient(cfg, run, "research").generate("s", "q")
            with pytest.raises(BudgetExceeded):
                run.reserve_external("rerank", 10)
        finally:
            release.set()
        assert first.result()
    assert (run.requests, run.tokens_charged, run.token_holds) == (1, 800, 0)
    assert run.stats()["unreported_usage"] == 1
    hold, output = run.reserve("final", 10, prompt_bound=300, output_limit=500)
    assert (hold, output) == (400, 100)


def test_external_and_per_worker_reservations(tmp_path):
    run = ResearchRun(load_config(tmp_path), max_requests=8, max_tokens=12000)
    hold = run.reserve_external("embedding", 100)
    run.record_external_usage("embedding", {"total_tokens": 30}, hold)
    hold = run.reserve_external("rerank", 200)
    run.record_external_usage("rerank", None, hold)
    assert run.stats()["charged_tokens"] == 30 + 456
    run.allocate_workers([{"id": 1}, {"id": 2}])
    assert run.decisions == {1: 1, 2: 0}
    run.reserve("research", 1)
    with pytest.raises(BudgetExceeded):
        run.reserve("research", 1)
    for task in (1, 2):
        run.reserve("submission", 1, task_id=task)
    for _ in range(3):
        run.reserve("final", 1)
    assert run.requests == 8
    with pytest.raises(BudgetExceeded):
        run.reserve("final", 1)


def test_coalesces_worker_reads_without_sharing_db(library):
    cfg, ids = library
    run = ResearchRun(cfg)
    run.scope = frozenset(ids[:1])
    barrier = threading.Barrier(2)

    def read():
        with closing(Database(cfg.db_path, readonly=True)) as db:
            catalog = resolve_scope(db, "encoder", ids[:1])
            tools = ResearchTools(cfg, db, run, catalog, "raw")
            barrier.wait(5)
            return tools.call("search_original", {"source_id": "P1", "query": "encoder"})

    with ThreadPoolExecutor(2) as pool:
        results = [f.result() for f in (pool.submit(read), pool.submit(read))]
    assert run.tools == run.reads == run.reused_tools == 1
    assert results[0]["evidence"] == results[1]["evidence"] and results[0]["evidence"]


def test_worker_keeps_originals_if_summary_calls_tool(library, monkeypatch):
    cfg, ids = library
    run = ResearchRun(cfg, max_requests=4)
    run.scope = frozenset(ids[:1])
    with closing(Database(cfg.db_path, readonly=True)) as db:
        catalog = resolve_scope(db, "encoder", ids[:1])
    task = {"id": 1, "goal": "method", "query": "encoder", "deliverable": "method", "catalog": catalog}
    run.allocate_workers([task])

    class SubmitOnly:
        enabled = True

        def __init__(self, *args):
            pass

        def structured(self, *args, **kwargs):
            assert self.stage == "submission"
            return {"action": "tool", "tool": "search_original", "args": {"query": "other"}}

    monkeypatch.setattr("researchwiki.research.researcher.ResearchClient", SubmitOnly)
    out = investigate(cfg, run, task, "raw")
    assert run.tools == 1 and out["evidence_ids"] and not out["findings"]
    assert "提交阶段收到无效行动" in out["gaps"]


def test_dependent_deliverables_keep_one_scoped_worker(tmp_path, monkeypatch):
    class Planner:
        enabled = True

        def __init__(self, *args):
            pass

        def structured(self, *args, **kwargs):
            return {
                "parallel": True,
                "tasks": [
                    {"goal": "a", "deliverable": "identify the split", "query": "split", "papers": ["P2"]},
                    {
                        "goal": "b",
                        "deliverable": "assess validity of split",
                        "query": "validity",
                        "papers": ["P1"],
                        "depends_on": [1],
                    },
                ],
            }

    cfg = load_config(tmp_path)
    monkeypatch.setattr(supervisor, "ResearchClient", Planner)
    cat = {"P1": ("a", "one"), "P2": ("b", "two"), "P3": ("c", "other")}
    _, _, tasks, parallel = supervisor.make_plan(cfg, ResearchRun(cfg), "q", cat, [], "raw")
    assert len(tasks) == 1 and not parallel
    assert set(tasks[0]["catalog"]) == {"P1", "P2"}
    assert tasks[0]["query"] == "split validity"
