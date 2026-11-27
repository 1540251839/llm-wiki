from __future__ import annotations

import time
import uuid
from queue import Queue
from threading import Event, Lock

from ..llm.client import LLMClient


class Cancelled(RuntimeError):
    pass


class BudgetExceeded(RuntimeError):
    pass


class ResearchRun:
    """A single request owns its evidence namespace, cancellation and ledger."""

    def __init__(self, config, run_id=None, *, max_requests=12, max_tools=10):
        self.id = str(uuid.UUID(str(run_id))) if run_id else str(uuid.uuid4())
        self.stop = Event()
        self.finished = Event()
        self.lock = Lock()
        self.events = Queue()
        self.started = time.monotonic()
        self.max_requests = min(12, max_requests)
        self.max_tools = min(10, max_tools)
        self.max_reads = 2 * self.max_tools
        self.reads = 0
        self.context_limit = max(8000, min(1000000, int(config.retrieval.get("max_context_chars", 48000))))
        self.requests = self.tools = self.prompt_chars = 0
        self.usage = {"prompt_tokens": 0, "completion_tokens": 0}
        self.external = {}
        self.queries = 0
        self.calls = []
        self.trace = []
        self.registry = {}
        self.keys = {}
        self.scope = frozenset()

    def check(self):
        if self.stop.is_set():
            raise Cancelled("深度科研分析已取消")

    def reserve(self, stage, size):
        with self.lock:
            self.check()
            limit = self.max_requests if stage == "final" else self.max_requests - 3
            # One shared exploration allowance, plus room for synthesis and attribution.
            char_limit = self.context_limit * (6 if stage == "final" else 3)
            if self.requests >= limit or self.prompt_chars + size > char_limit:
                raise BudgetExceeded("本轮模型请求或上下文预算已用尽")
            self.requests += 1
            self.prompt_chars += size

    def reserve_external(self, kind, size):
        """Charge an actual optional embedding/rerank HTTP request before dispatch."""
        self.reserve(kind, size)
        with self.lock:
            entry = self.external.setdefault(kind, {"requests": 0, "reported_tokens": 0, "usage_reports": 0})
            entry["requests"] += 1

    def record_external_usage(self, kind, usage):
        if not isinstance(usage, dict):
            return
        tokens = usage.get("total_tokens", usage.get("prompt_tokens"))
        if type(tokens) is int and tokens >= 0:
            with self.lock:
                self.external[kind]["reported_tokens"] += tokens
                self.external[kind]["usage_reports"] += 1
                self.usage["prompt_tokens"] += tokens

    def tool_slot(self):
        with self.lock:
            self.check()
            if self.tools >= self.max_tools:
                raise BudgetExceeded("本轮工具预算已用尽")
            self.tools += 1

    def read_slot(self, count=1):
        with self.lock:
            self.check()
            if self.reads + count > self.max_reads:
                raise BudgetExceeded("本轮论文读取预算已用尽")
            self.reads += count

    def register(self, item):
        span = item["sources"][0]
        if not span.get("source_hash_verified") or span["source_id"] not in self.scope:
            raise ValueError("证据超出范围或原文身份未通过核对")
        key = tuple(
            span[k]
            for k in ("source_id", "parser_id", "parser_version", "page_number", "char_start", "char_end")
        )
        key += (item["evidence_type"], item.get("claim_id"))
        with self.lock:
            self.check()
            if key not in self.keys:
                eid = "E" + str(len(self.keys) + 1)
                self.keys[key] = eid
                self.registry[eid] = item
            return self.keys[key]

    def status(self, stage, **fields):
        self.check()
        with self.lock:
            status = {"stage": stage, "run_id": self.id, "evidence_count": len(self.registry), **fields}
            self.trace.append(status)
            self.events.put({"event": "status", "data": status})

    def stats(self):
        with self.lock:
            return {
                "requests": self.requests,
                "retrieval_queries": self.queries,
                "retrieval_external": {k: dict(v) for k, v in self.external.items()},
                "tool_calls": self.tools,
                "read_operations": self.reads,
                "prompt_chars": self.prompt_chars,
                **self.usage,
                "elapsed_seconds": round(time.monotonic() - self.started, 2),
                "calls": list(self.calls),
            }


class ResearchClient(LLMClient):
    """All structured, generation and verification requests cross this one boundary."""

    def __init__(self, config, run, stage):
        super().__init__({**config.llm, "max_retries": 0, "json_max_retries": 0})
        self.run = run
        self.stage = stage

    def generate(self, system, user, **options):
        self.run.reserve(self.stage, len(system) + len(user))
        started = time.monotonic()
        try:
            value = super().generate(system, user, **options)
            self.run.check()
            return value
        finally:
            usage = self.last_response_meta.get("usage", {})
            with self.run.lock:
                for k in self.run.usage:
                    self.run.usage[k] += int(usage.get(k, 0))
                self.run.calls.append(
                    {
                        "stage": self.stage,
                        "seconds": round(time.monotonic() - started, 2),
                        "tokens": int(usage.get("total_tokens", 0)),
                    }
                )

    def stream_generate(self, system, user, temperature=0.2):
        # Publish only the verified answer. Accounting is identical for both policies.
        yield self.generate(system, user, temperature=temperature)
