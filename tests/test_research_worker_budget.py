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
    meter = run.tool_slot()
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
                meter.reserve_external("rerank", 10)
        finally:
            release.set()
        assert first.result()
    assert (run.requests, run.tokens_charged, run.token_holds) == (1, 800, 0)
    assert run.stats()["unreported_usage"] == 1
    hold, output = run.reserve("final", 10, prompt_bound=300, output_limit=500)
    assert (hold, output) == (400, 100)


def test_external_and_per_worker_reservations(tmp_path):
    run = ResearchRun(load_config(tmp_path), max_requests=8, max_tokens=12000)
    meter = run.tool_slot()
    hold = meter.reserve_external("embedding", 100)
    meter.record_external_usage("embedding", {"total_tokens": 30}, hold)
    hold = meter.reserve_external("rerank", 200)
    meter.record_external_usage("rerank", None, hold)
    stats = run.stats()
    assert stats["charged_tokens"] == 30 + 456  # Preserve the optional total Token cap.
    assert stats["requests"] == stats["prompt_chars"] == 0
    assert stats["tool_calls"] == 1
    assert stats["retrieval_external"]["embedding"]["reported_tokens"] == 30
    assert stats["retrieval_external"]["rerank"]["requests"] == 1
    run.allocate_workers([{"id": 1}, {"id": 2}])
    assert run.decisions == {1: 2, 2: 1}
    for _ in range(3):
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


def test_retrieval_request_limits_are_per_tool_and_run_wide(tmp_path):
    run = ResearchRun(load_config(tmp_path))
    meters = [run.tool_slot() for _ in range(10)]

    def retrieve(meter):
        for kind in ("embedding", "rerank"):
            hold = meter.reserve_external(kind, 100)
            meter.record_external_usage(kind, {"total_tokens": 10}, hold)
            with pytest.raises(RuntimeError, match="retrieval request limit"):
                meter.reserve_external(kind, 100)

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(retrieve, meters))
    stats = run.stats()
    assert stats["requests"] == stats["prompt_chars"] == 0
    assert stats["tool_calls"] == 10
    for kind in ("embedding", "rerank"):
        assert stats["retrieval_external"][kind] == {
            "requests": 10, "reported_tokens": 100, "usage_reports": 10, "skipped_by_tool_limit": 10,
        }
    with pytest.raises(BudgetExceeded, match="工具预算"):
        run.tool_slot()
    for _ in range(9):
        run.reserve("research", 1)
    for _ in range(3):
        run.reserve("final", 1)
    assert run.stats()["requests"] == 12


def test_search_tool_shares_one_meter_for_embedding_and_rerank(library, monkeypatch):
    cfg, ids = library
    run = ResearchRun(cfg)
    run.scope = frozenset(ids[:1])
    observed = []

    def acquire(config, db, query, limit, scope, trace, **options):
        meter = config.retrieval["vector"]["_request_meter"]
        assert meter is config.retrieval["rerank"]["_request_meter"]
        assert config.retrieval["evidence_strategy"] == "A2"
        assert scope == "raw" and options["source_ids"] == ids[:1]
        for kind in ("embedding", "rerank"):
            hold = meter.reserve_external(kind, 10)
            meter.record_external_usage(kind, {"total_tokens": 1}, hold)
            with pytest.raises(RuntimeError, match="retrieval request limit"):
                meter.reserve_external(kind, 10)
        observed.append(meter)
        return []

    monkeypatch.setattr("researchwiki.research.tools.acquire_evidence", acquire)
    with closing(Database(cfg.db_path, readonly=True)) as db:
        tools = ResearchTools(cfg, db, run, resolve_scope(db, "encoder", ids[:1]), "raw")
        tools.call("search_original", {"source_id": "P1", "query": "encoder"})
        tools.call("search_original", {"source_id": "P1", "query": "propagation"})
    assert len(observed) == 2 and observed[0] is not observed[1]
    assert run.tools == run.reads == 2 and run.requests == 0


@pytest.mark.parametrize("stage,reason", [
    ("decision", "本轮模型请求或上下文预算已用尽"),
    ("decision", "本轮模型 Token 预算已用尽"),
    ("tool", "本轮工具预算已用尽"),
    ("tool", "本轮论文读取预算已用尽"),
    ("submission", "本轮模型 Token 预算已用尽"),
])
def test_worker_preserves_budget_reason(library, monkeypatch, stage, reason):
    cfg, ids = library
    run = ResearchRun(cfg, max_requests=4 if stage == "submission" else 12)
    run.scope = frozenset(ids[:1])
    with closing(Database(cfg.db_path, readonly=True)) as db:
        catalog = resolve_scope(db, "encoder", ids[:1])
    task = {"id": 1, "goal": "method", "query": "encoder", "deliverable": "method", "catalog": catalog}
    if stage == "submission":
        run.allocate_workers([task])

    class Client:
        enabled = True

        def __init__(self, *args):
            self.stage = "research"

        def structured(self, *args, **kwargs):
            if stage == "decision" or self.stage == "submission":
                raise BudgetExceeded(reason)
            return {"action": "tool", "tool": "search_original",
                    "args": {"source_id": "P1", "query": "encoder"}}

    monkeypatch.setattr("researchwiki.research.researcher.ResearchClient", Client)
    if stage == "tool":
        def blocked(*args):
            raise BudgetExceeded(reason)
        monkeypatch.setattr(ResearchTools, "call", blocked)
    result = investigate(cfg, run, task, "raw")
    assert reason in result["gaps"]
    assert "后续取证预算已用尽" not in result["gaps"]
    assert "研究预算已用尽" not in result["gaps"]
    if stage == "submission":
        assert result["evidence_ids"]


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
