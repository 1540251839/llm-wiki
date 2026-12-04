from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from itertools import zip_longest
import json
import re
from queue import Empty
import sqlite3
from threading import Thread

from ..index.database import Database
from ..qa.engine import answer_events
from ..qa.augmented import paper_only
from ..qa.query import classify_research_intent, answer_profile
from ..qa.retrieval import _validated_span
from ..graph.retrieval import _current_hits
from .coverage import assess, gap_target, coverage_record
from .prompts import PLAN
from .researcher import investigate
from .runtime import BudgetExceeded, ResearchRun, ResearchClient, Cancelled
from .tools import resolve_scope_with_origin, ResearchTools


def make_plan(config, run, question, catalog, history, scope):
    client = ResearchClient(config, run, "plan")
    default = {
        "goal": question,
        "deliverable": question,
        "query": question[:500],
        "catalog": catalog,
        "id": 1,
    }
    if not client.enabled:
        return question, [question], [default], False
    try:
        data = client.structured(
            PLAN,
            json.dumps(
                {
                    "question": question,
                    "prior_questions": [t["question"] for t in history[-3:]],
                    "source_scope": scope,
                    "papers": {h: t for h, (_, t) in catalog.items()},
                },
                ensure_ascii=False,
            ),
            max_output_tokens=1100,
        )
    except Cancelled:
        raise
    except (RuntimeError, ValueError, OSError):
        return question, [question], [default], False
    tasks = []
    dependent = False
    for part in (data.get("tasks") if isinstance(data.get("tasks"), list) else [])[:3]:
        if not isinstance(part, dict) or not all(
            isinstance(part.get(k), str) and part[k].strip() for k in ("goal", "deliverable", "query")
        ):
            continue
        handles = part.get("papers", [])
        if not isinstance(handles, list) or not all(isinstance(h, str) and h in catalog for h in handles):
            continue
        dependent |= bool(part.get("depends_on"))
        tasks.append(
            {
                "id": len(tasks) + 1,
                "goal": part["goal"][:300],
                "deliverable": part["deliverable"][:300],
                "query": part["query"][:500],
                "catalog": {h: catalog[h] for h in handles} if handles else catalog,
            }
        )
    if len(tasks) > 1 and (dependent or data.get("parallel") is not True):
        # A worker cannot consume another worker's unpublished observations.
        # Keep dependent steps together with their combined authorized sources.
        tasks = [
            {
                "id": 1,
                "goal": question,
                "deliverable": "；".join(dict.fromkeys(t["deliverable"] for t in tasks))[:900],
                "query": " ".join(dict.fromkeys(t["query"] for t in tasks))[:500],
                "catalog": {h: value for t in tasks for h, value in t["catalog"].items()},
            }
        ]
    questions = data.get("questions", [])
    return (
        str(data.get("goal") or question)[:500],
        [q[:300] for q in questions[:5] if isinstance(q, str)] if isinstance(questions, list) else [question],
        tasks or [default],
        len(tasks) > 1 and data.get("parallel") is True,
    )


def empty_result(message, reason):
    return {
        "answer": message,
        "mode": "no_evidence",
        "reason": reason,
        "sources": [],
        "claims": [],
        "checks": [],
        "statements": [],
    }


def run_analysis(
    config,
    run,
    question,
    *,
    source_ids=None,
    evidence_scope="hybrid",
    answer_policy=None,
    history=(),
    conversation_id=None,
    top_k=None,
    experiment_ids=None,
    fixed=False,
    single_worker=False,
    coverage=None,
    followup=None,
    evidence_sufficiency=None,
    selected_background="",
    **unused,
):
    policy = answer_policy or config.qa["answer_policy"]
    trace = {}
    outcomes = []
    # Explicit benchmark controls retain the historical one-pass path.
    refine_requested = (
        coverage is None and followup is None and not fixed and not single_worker
        and config.qa.get("research_refinement", True)
    )
    refinement = False
    coverage = config.qa.get("research_coverage", False) if coverage is None else coverage
    followup = followup or ("targeted" if coverage else "legacy")
    targets, hits, needs, context = [], [], [], []
    requested_assessment = evidence_sufficiency if evidence_sufficiency is not None else config.qa.get("evidence_sufficiency", "rules")
    assessment_mode = "off" if requested_assessment == "off" else "rules"

    def finish(result):
        run.check()
        final_ids = {
            s["retrieval_key"]: s["citation_index"]
            for s in result.get("sources", [])
            if s.get("retrieval_key")
        }
        result["research_citations"] = {
            eid: final_ids[item["retrieval_key"]]
            for eid, item in run.registry.items()
            if item["retrieval_key"] in final_ids
        }
        if trace:
            result["research_coverage"] = coverage_record(
                question, targets, hits, needs, context, result, catalog, outcomes, run.registry
            )
        if assessment_mode != "off" and "evidence_sufficiency" not in result:
            from ..qa.sufficiency import assess
            result["evidence_sufficiency"] = assess(question, [], source_ids=targets or source_ids, mode="rules")
        if requested_assessment == "llm" and result.get("evidence_sufficiency"):
            result["evidence_sufficiency"]["semantic_status"] = "disabled_for_deep_budget"
        result.update(
            research_mode="deep",
            run_id=run.id,
            answer_policy=policy,
            conversation_id=conversation_id,
            research_tasks=outcomes,
            research_plan=trace,
            research_usage=run.stats(),
            evidence_count=len(run.registry),
            retrieval_trace=list(run.trace),
        )
        return result

    if experiment_ids is not None:
        return finish(
            empty_result(
                "当前协同分析路径暂不支持直接指定实验行；请使用统一问答入口进行实验记录比较。", "experiment_scope_unsupported"
            )
        )
    with closing(Database(config.db_path, readonly=True)) as db:
        catalog, scope_origin = resolve_scope_with_origin(db, question, source_ids, history)
        # Keep planning prompts bounded; the shortlist is always drawn from the authorized scope.
        authorized_count = len(catalog)
        if scope_origin == "library" and len(catalog) > 24:
            ranked = ResearchTools(config, db, run, catalog, evidence_scope).discover(
                question, 24, whole_library=True
            )
            keys = list(dict.fromkeys([*ranked, *catalog]))[:24]
            catalog = {h: catalog[h] for h in keys}
    run.scope = frozenset(sid for sid, _ in catalog.values())
    if not run.scope:
        return finish(empty_result("当前论文范围为空，无法开展科研分析。", "empty_source_scope"))
    goal, questions, tasks, parallel = make_plan(config, run, question, catalog, history, evidence_scope)
    if single_worker:
        tasks = [
            {
                "id": 1,
                "goal": goal,
                "deliverable": "；".join(questions) or question,
                "query": " ".join(t["query"] for t in tasks)[:500],
                "catalog": catalog,
            }
        ]
        parallel = False
    if scope_origin != "library":
        targets = [sid for sid, _ in catalog.values()]
    # A small, opt-out extension for explicitly scoped multi-paper research.
    # Protect four final requests for generation, review and one targeted addition.
    refinement = refine_requested and len(targets) > 1
    if refinement:
        coverage = True
        followup = "targeted"
        run.final_reserve = 4
    if coverage and targets:
        assigned = {h for t in tasks for h in t["catalog"]}
        for h, paper in catalog.items():
            if h not in assigned:
                task = min(tasks, key=lambda t: len(t["catalog"]))
                task["catalog"] = {**task["catalog"], h: paper}
    trace = {
        "evidence_scope": evidence_scope,
        "scope_origin": scope_origin,
        "authorized_papers": authorized_count,
        "shortlisted_papers": len(catalog),
        "goal": goal,
        "questions": questions,
        "parallel": parallel and len(tasks) > 1,
        "refinement": refinement,
        "source_ids": sorted(run.scope),
        "source_titles": {sid: title for sid, title in catalog.values()},
        "tasks": [
            {
                "id": t["id"],
                "goal": t["goal"],
                "deliverable": t["deliverable"],
                "source_ids": [s for s, _ in t["catalog"].values()],
            }
            for t in tasks
        ],
    }
    run.status("research_plan", plan=trace, message="研究计划已生成")
    run.allocate_workers(tasks)
    with ThreadPoolExecutor(max_workers=2 if parallel else 1, thread_name_prefix="researcher") as pool:
        futures = {
            pool.submit(
                investigate, config, run, t, evidence_scope, fixed=fixed, turns=4 if len(tasks) < 3 else 3
            ): t
            for t in tasks
        }
        for future in as_completed(futures):
            run.check()
            t = futures[future]
            try:
                value = future.result()
            except Cancelled:
                raise
            except Exception as exc:
                value = {
                    "task": t["id"],
                    "goal": t["goal"],
                    "deliverable": t["deliverable"],
                    "findings": [],
                    "evidence_ids": [],
                    "read_papers": [],
                    "gaps": ["子任务失败：" + type(exc).__name__],
                    "status": "failed",
                }
            outcomes.append(value)
            run.status(
                "task_completed",
                task=t["id"],
                status=value["status"],
                read_papers=value["read_papers"],
                message=t["goal"],
            )
    outcomes.sort(key=lambda x: x["task"])
    with closing(Database(config.db_path, readonly=True)) as db:
        attempted = set()
        for _ in range(2 if refinement else 1):
            run.check()
            if run.tools >= run.max_tools:
                break
            missing = next((r for r in outcomes if not r["evidence_ids"]), None)
            target = None
            if followup in {"targeted", "extension"}:
                initial, initial_needs = assess(
                    question, tasks, list(run.registry.values()), targets, len(run.registry)
                )
                target = gap_target(tasks, outcomes, targets, initial, initial_needs, excluded=attempted)
            elif missing:
                t = tasks[missing["task"] - 1]
                target = t, next(iter(t["catalog"])), "paper", t["query"]
            if not target:
                break
            t, h, facet, query = target
            missing = outcomes[t["id"] - 1]
            sid = t["catalog"][h][0]
            attempted.add((sid, facet))
            args = {"source_id": h, "query": query, "limit": 3}
            if evidence_scope == "wiki":
                name = "get_claims"
            elif refinement and facet == "paper":
                # An absent paper need not contain a recognizable methods section.
                name = "search_original"
            elif followup == "targeted":
                from ..qa.paper_reading import reading_intent

                name = "read_sections"
                args["section"] = {
                    "conditions": "experiments",
                    "result": "experiments",
                    "ablation": "experiments",
                    "dataset": "experiments",
                    "limitation": "limitations",
                    "loss": "module",
                }.get(facet, reading_intent(query) or "methods")
            else:
                name = "search_original"
                if followup == "extension":
                    args["query"] = question[:500]
            record = {"source_id": sid, "facet": facet, "tool": name, "strategy": followup}
            trace["followup"] = record
            if refinement:
                trace.setdefault("followups", []).append(record)
            try:
                before = set(run.registry)
                more = ResearchTools(config, db, run, t["catalog"], evidence_scope).call(name, args)
                found = [r["id"] for r in more["evidence"]]
                record["new_to_task"] = len(set(found) - set(missing["evidence_ids"]))
                if refinement:
                    record["new_evidence"] = len(set(run.registry) - before)
                if found:
                    missing["evidence_ids"] = list(dict.fromkeys([*missing["evidence_ids"], *found]))
                    missing["read_papers"] = list(dict.fromkeys([*missing["read_papers"], sid]))
                    if missing["status"] != "completed":
                        missing["status"] = "partial"
                    missing["gaps"] = [g for g in missing["gaps"] if g != "在本任务范围内未找到可定位的证据"]
                run.status(
                    "tool_completed",
                    task=t["id"],
                    tool=name,
                    read_papers=missing["read_papers"],
                    message="补查完成",
                )
                run.status(
                    "task_completed",
                    task=t["id"],
                    status=missing["status"],
                    read_papers=missing["read_papers"],
                    message=t["goal"],
                )
            except Cancelled:
                raise
            except BudgetExceeded as exc:
                missing["gaps"].append(str(exc))
                record["status"] = "budget_exhausted"
                break
            except (ValueError, RuntimeError, sqlite3.Error, OSError):
                missing["gaps"].append("补查未取得资料")
                record["status"] = "failed"
        # Interleave independently collected evidence; revalidate just before publication context is built.
        groups = []
        for task in outcomes:
            preferred = [i for f in task["findings"] for i in f["evidence_ids"]]
            groups.append(list(dict.fromkeys(preferred + task["evidence_ids"])))
        keys = list(dict.fromkeys(i for turn in zip_longest(*groups) for i in turn if i))
        docs = {}
        hits = []
        for key in keys:
            item = run.registry[key]
            if _validated_span(config, db, item["sources"][0], docs) and _current_hits(config, [item]):
                hits.append(item)
    selected, needs = assess(question, tasks, hits, targets, top_k or config.top_k)
    if not hits:
        return finish(
            empty_result("本轮没有取得可核对的原文证据。可调整研究问题或论文范围。", "no_research_evidence")
        )
    final_hits = selected if coverage else hits
    intent = classify_research_intent(question)
    # Study notes can guide organization but never receive a citation number.
    brief = [
        {
            "goal": t["goal"],
            "deliverable": t["deliverable"],
            "notes": [f["text"] for f in t["findings"][:3]],
            "gaps": t["gaps"][:2],
        }
        for t in outcomes
    ]
    names = {h: t for h, (_, t) in catalog.items()}
    brief_text = re.sub(
        r"\bP[0-9]+\b", lambda m: names.get(m.group(), m.group()), json.dumps(brief, ensure_ascii=False)
    )
    requested_analysis = bool(
        re.search(r"假设|建议|创新|可证伪|设计.{0,8}实验|propose|design an experiment", question, re.I)
    )
    opts = {
        **config.retrieval,
        **config.qa,
        "qa_variant": "B3",
        "answer_policy": policy,
        "top_k": top_k or config.top_k,
        "wiki_language": config.wiki_language,
        "source_ids": sorted(run.scope),
        "source_restricted": scope_origin != "library" or policy == "grounded",
        "deep_grounded": policy == "grounded",
        "reading_background": policy == "augmented" and requested_analysis and not paper_only(question, {}),
        "research_intent": intent,
        "reading_profile": answer_profile(question, {"research_intent": intent}),
        "research_brief": brief_text[:2400],
        "selected_background": selected_background,
        "research_comparison": bool(coverage and len(targets) > 1),
        "research_revision": refinement,
        "evidence_sufficiency": assessment_mode,
        "sufficiency_source_ids": targets or source_ids,
        "evidence_needs": needs if coverage else [],
        "fallback_strategy": "evidence",
        "research_verify": lambda: run.status("research_verification", message="正在核对回答与所引原文"),
    }
    run.status("research_synthesis", message="正在按研究问题整理原文并生成回答")
    for event in answer_events(
        question, final_hits, ResearchClient(config, run, "final"), context_config=opts
    ):
        run.check()
        if event["event"] == "sources":
            context = event["data"]["sources"]
        if event["event"] == "result":
            result = event["data"]
            # A paper can be deleted or a Claim withdrawn while the model is answering.
            with closing(Database(config.db_path, readonly=True)) as db:
                current_docs = {}
                current = [
                    item
                    for item in _current_hits(config, final_hits)
                    if _validated_span(config, db, item["sources"][0], current_docs)
                ]
            if len(current) != len(final_hits):
                hits = current
                _, needs = assess(question, tasks, hits, targets, top_k or config.top_k)
                opts["evidence_needs"] = needs if coverage else []
                context = []
                for fallback in answer_events(question, current, None, context_config=opts):
                    if fallback["event"] == "sources":
                        context = fallback["data"]["sources"]
                    elif fallback["event"] == "result":
                        result = fallback["data"]
                result["reason"] = "research_sources_changed"
            return finish(result)
    raise RuntimeError("研究流程缺少最终结果")


def start_analysis(config, run, question, options):
    def work():
        try:
            result = run_analysis(config, run, question, **options)
            run.check()
            run.events.put({"event": "result", "data": result})
        except Cancelled:
            pass
        except Exception:
            run.events.put({"event": "error", "data": {"message": "科研协同分析未能完成，请重新运行。"}})
        finally:
            run.finished.set()
            run.events.put(None)

    Thread(target=work, daemon=True, name="deep-research-" + run.id[:8]).start()


async def deep_research_events(config, question, *, run=None, disconnected=None, **options):
    run = run or ResearchRun(config)
    start_analysis(config, run, question, options)
    try:
        yield {
            "event": "status",
            "data": {"stage": "research_started", "message": "正在准备多智能体协同分析", "run_id": run.id},
        }
        while not run.stop.is_set():
            if disconnected and await disconnected():
                break
            try:
                item = await asyncio.to_thread(run.events.get, True, 0.20)
            except Empty:
                continue
            if item is None or run.stop.is_set():
                break
            yield item
    finally:
        run.stop.set()
