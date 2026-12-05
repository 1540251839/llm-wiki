from __future__ import annotations

from concurrent.futures import Future, TimeoutError
import time
import uuid
from queue import Queue
from threading import Event, Lock

from ..llm.client import LLMClient


class Cancelled(RuntimeError):
    pass


class BudgetExceeded(RuntimeError):
    pass


class ToolRetrievalMeter:
    """One executed tool may make at most one embedding and one rerank request."""

    def __init__(self, run):
        self.run = run
        self.used = set()

    def reserve_external(self, kind, size):
        run = self.run
        with run.lock:
            run.check()
            if kind not in {"embedding", "rerank"}:
                raise ValueError("Unknown retrieval request kind")
            if kind in self.used:
                entry = run.external[kind]
                entry["skipped_by_tool_limit"] = entry.get("skipped_by_tool_limit", 0) + 1
                # Existing retrieval clients fall back to available lexical/
                # ranking signals; do not abort the tool.
                raise RuntimeError("retrieval request limit for this tool")
            hold = 0
            if run.max_tokens is not None:
                # Preserve the optional total Token cap and protected synthesis
                # allowances; do not spend model-request or model-context slots.
                hold = size + 256
                ceiling = run.max_tokens * 2 // 3 - run.submission_tokens * len(run.submissions)
                if run.tokens_charged + run.token_holds + hold > ceiling:
                    raise BudgetExceeded("本轮模型 Token 预算已用尽")
                run.token_holds += hold
            self.used.add(kind)
            entry = run.external.setdefault(kind, {"requests": 0, "reported_tokens": 0, "usage_reports": 0})
            entry["requests"] += 1
            return hold

    def record_external_usage(self, kind, usage, hold=0):
        self.run.record_external_usage(kind, usage, hold)


class ResearchRun:
    """A single request owns its evidence namespace, cancellation and ledger."""

    def __init__(self, config, run_id=None, *, max_requests=12, max_tools=10, max_tokens=None):
        self.id = str(uuid.UUID(str(run_id))) if run_id else str(uuid.uuid4())
        self.stop = Event()
        self.finished = Event()
        self.lock = Lock()
        self.events = Queue()
        self.started = time.monotonic()
        self.max_requests = min(12, max_requests)
        self.max_tools = min(10, max_tools)
        self.final_reserve = 3
        self.max_tokens = config.qa.get("research_max_tokens") if max_tokens is None else max_tokens
        if self.max_tokens is not None and (type(self.max_tokens) is not int or self.max_tokens <= 0):
            raise ValueError("max_tokens must be a positive integer")
        self.token_holds = self.tokens_charged = self.unknown_usage = 0
        self.submissions = set()
        self.decisions = {}
        self.submission_tokens = 0
        self.tool_results = {}
        self.reused_tools = 0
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

    def allocate_workers(self, tasks):
        """Partition exploration turns, leaving a final reporting turn per worker when possible."""
        with self.lock:
            available = max(0, self.max_requests - self.final_reserve - self.requests)
            self.submission_tokens = (self.max_tokens or 0) // (4 * max(1, len(tasks)))
            for index, task in enumerate(tasks):
                share = available // len(tasks) + int(index < available % len(tasks))
                self.decisions[task["id"]] = max(0, share - 1)
                if share:
                    self.submissions.add(task["id"])

    def release_worker(self, task_id):
        with self.lock:
            self.submissions.discard(task_id)

    def reserve(self, stage, size, *, prompt_bound=0, output_limit=0, task_id=None):
        with self.lock:
            self.check()
            final = stage == "final"
            submit = stage == "submission" and task_id in self.submissions
            limit = (
                self.max_requests if final else self.max_requests - self.final_reserve - len(self.submissions) + int(submit)
            )
            char_limit = self.context_limit * (6 if final else 3)
            if self.requests >= limit or self.prompt_chars + size > char_limit:
                raise BudgetExceeded("本轮模型请求或上下文预算已用尽")
            hold = 0
            if self.max_tokens is not None:
                # Leave one third of the run token allowance for synthesis and attribution.
                ceiling = self.max_tokens if final else self.max_tokens * 2 // 3
                if not final:
                    ceiling -= self.submission_tokens * (len(self.submissions) - int(submit))
                left = ceiling - self.tokens_charged - self.token_holds - prompt_bound
                if left < int(output_limit > 0):
                    raise BudgetExceeded("本轮模型 Token 预算已用尽")
                output_limit = min(left, output_limit)
                hold = prompt_bound + output_limit
                self.token_holds += hold
            if submit:
                self.submissions.remove(task_id)
            self.requests += 1
            self.prompt_chars += size
            return hold, output_limit

    def _settle(self, hold, tokens):
        # Caller holds lock. Unknown provider usage keeps the full authorized charge.
        self.token_holds -= hold
        known = type(tokens) is int and tokens >= 0
        self.tokens_charged += tokens if known else hold
        self.unknown_usage += int(not known)

    def record_external_usage(self, kind, usage, hold=0):
        usage = usage if isinstance(usage, dict) else {}
        tokens = usage.get("total_tokens", usage.get("prompt_tokens"))
        with self.lock:
            self._settle(hold, tokens)
            if type(tokens) is int and tokens >= 0:
                self.external[kind]["reported_tokens"] += tokens
                self.external[kind]["usage_reports"] += 1
                self.usage["prompt_tokens"] += tokens

    def read_once(self, key, read):
        """Concurrent workers reuse an exact, already authorized task-local tool request."""
        with self.lock:
            self.check()
            future = self.tool_results.get(key)
            if future is None:
                future = self.tool_results[key] = Future()
                first = True
            else:
                first = False
                self.reused_tools += 1
        if first:
            try:
                output = read()
                self.check()
                future.set_result(output)
                return output
            except BaseException as exc:
                with self.lock:
                    future.set_exception(exc)
                    self.tool_results.pop(key, None)
                raise
        while True:
            self.check()
            try:
                return {**future.result(timeout=0.2), "reused": True}
            except TimeoutError:
                if future.done():
                    return {**future.result(), "reused": True}

    def tool_slot(self):
        with self.lock:
            self.check()
            if self.tools >= self.max_tools:
                raise BudgetExceeded("本轮工具预算已用尽")
            self.tools += 1
        return ToolRetrievalMeter(self)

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
                "max_tokens": self.max_tokens,
                "charged_tokens": self.tokens_charged,
                "reserved_tokens": self.token_holds,
                "unreported_usage": self.unknown_usage,
                "reused_tools": self.reused_tools,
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
        requested = options.get("max_output_tokens") or self.max_output_tokens
        prompt_bound = len(system.encode("utf-8")) + len(user.encode("utf-8")) + 256
        task_id = getattr(self, "task_id", None)
        hold, output = self.run.reserve(
            self.stage,
            len(system) + len(user),
            prompt_bound=prompt_bound,
            output_limit=requested,
            task_id=task_id,
        )
        options["max_output_tokens"] = output
        self.last_response_meta = {}
        started = time.monotonic()
        try:
            value = super().generate(system, user, **options)
            self.run.check()
            return value
        finally:
            usage = self.last_response_meta.get("usage", {})
            with self.run.lock:
                self.run._settle(hold, usage.get("total_tokens"))
                for k in self.run.usage:
                    self.run.usage[k] += int(usage.get(k, 0))
                self.run.calls.append(
                    {
                        "stage": self.stage,
                        "task": task_id,
                        "prompt_upper_bound": prompt_bound,
                        "output_limit": output,
                        "seconds": round(time.monotonic() - started, 2),
                        "tokens": int(usage.get("total_tokens", 0)),
                    }
                )

    def stream_generate(self, system, user, temperature=0.2):
        # Publish only the verified answer. Accounting is identical for both policies.
        yield self.generate(system, user, temperature=temperature)
