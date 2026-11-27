import json
import sqlite3

from ..index.database import Database
from .prompts import ACTION, SUBMISSION
from .runtime import BudgetExceeded, Cancelled, ResearchClient
from .tools import ResearchTools


def _accept_report(action, seen, findings, gaps):
    if action.get("action") not in {None, "submit", "submit_findings", "gap", "finish"}:
        gaps.append("提交阶段收到无效行动")
        return
    for f in (action.get("findings") or [])[:6]:
        if not isinstance(f, dict):
            continue
        ids = f.get("evidence_ids")
        if (
            isinstance(f.get("text"), str)
            and isinstance(ids, list)
            and ids
            and all(isinstance(i, str) and i in seen for i in ids)
        ):
            findings.append({"text": f["text"][:450], "evidence_ids": list(dict.fromkeys(ids))})
        else:
            gaps.append("研究发现引用了未读取的证据，已丢弃")
    gaps.extend(g[:200] for g in (action.get("gaps") or [])[:4] if isinstance(g, str))


def investigate(config, run, task, scope, *, fixed=False, turns=4):
    db = Database(config.db_path, readonly=True)
    try:
        tools = ResearchTools(config, db, run, task["catalog"], scope)
        client = ResearchClient(config, run, "research")
        client.task_id = task["id"]
        observations = []
        seen = []
        findings = []
        gaps = []
        status = "partial"
        calls = 0
        read = set()
        run.status("task_started", task=task["id"], message=task["goal"])
        submitted = False
        decisions = run.decisions.get(task["id"], turns)
        direct_read = fixed or not client.enabled or decisions == 0
        for turn in range(min(3, len(tools.catalog)) if direct_read else min(turns, decisions)):
            run.check()
            if direct_read:
                # Fixed multi-query comparator; each planned query is executed once per paper.
                handles = list(tools.catalog)
                h = handles[turn]
                name = "get_claims" if scope == "wiki" else "search_original"
                action = {
                    "action": "tool",
                    "tool": name,
                    "args": {"source_id": h, "query": task["query"], "limit": 4},
                }
            else:
                try:
                    action = client.structured(
                        ACTION,
                        json.dumps(
                            {
                                "goal": task["goal"],
                                "deliverable": task["deliverable"],
                                "query": task["query"],
                                "papers": {h: t for h, (_, t) in tools.catalog.items()},
                                "tools": tools.menu(),
                                "sections": [
                                    "methods",
                                    "overview",
                                    "experiments",
                                    "limitations",
                                    "transfer",
                                    "detailed",
                                    "module",
                                ],
                                "observations": observations,
                                "remaining_tool_calls": 3 - calls,
                            },
                            ensure_ascii=False,
                        ),
                        max_output_tokens=850,
                    )
                except BudgetExceeded:
                    gaps.append("后续取证预算已用尽")
                    break
            kind = action.get("action")
            if isinstance(kind, str) and kind in tools.allowed and isinstance(action.get("args"), dict):
                action = {**action, "tool": kind}
                kind = "tool"
            if kind == "submit_findings":
                kind = "submit"
            if kind == "tool":
                if calls >= 3:
                    gaps.append("已达到子任务工具上限")
                    break
                calls += 1
                try:
                    out = tools.call(action.get("tool"), action.get("args"))
                except BudgetExceeded:
                    gaps.append("后续取证预算已用尽")
                    break
                except (ValueError, sqlite3.Error, OSError) as exc:
                    out = {"error": str(exc)[:160]}
                if out.get("evidence"):
                    repeated = [e["id"] for e in out["evidence"] if e["id"] in seen]
                    out = {**out, "evidence": [e for e in out["evidence"] if e["id"] not in seen]}
                    if repeated:
                        out["previously_read"] = repeated
                observations.append(out)
                for e in out.get("evidence", []):
                    if e["id"] not in seen:
                        seen.append(e["id"])
                    read.add(tools.catalog[e["paper"]][0])
                run.status(
                    "tool_completed",
                    task=task["id"],
                    reused=out.get("reused", False),
                    tool=action.get("tool")
                    if isinstance(action.get("tool"), str) and action.get("tool") in tools.allowed
                    else "invalid",
                    status="failed" if "error" in out else "completed",
                    read_papers=sorted(read),
                    message=task["goal"],
                )
                if out.get("error"):
                    gaps.append("工具未能提供结果：" + out["error"])
                continue
            if kind in {"submit", "gap", "finish"}:
                _accept_report(action, seen, findings, gaps)
                submitted = True
                status = "completed" if findings and not gaps else "partial"
                break
            gaps.append("未知研究行动")
            break
        if not submitted and client.enabled and seen:
            client.stage = "submission"
            summary = client.structured(
                SUBMISSION,
                json.dumps(
                    {
                        "goal": task["goal"],
                        "deliverable": task["deliverable"],
                        "papers": {h: t for h, (_, t) in tools.catalog.items()},
                        "observations": observations,
                    },
                    ensure_ascii=False,
                ),
                max_output_tokens=850,
            )
            _accept_report(summary, seen, findings, gaps)
            status = "completed" if findings and not gaps else "partial"
    except Cancelled:
        raise
    except (BudgetExceeded, RuntimeError, ValueError, TypeError, sqlite3.Error, OSError) as exc:
        gaps.append(
            "研究预算已用尽" if isinstance(exc, BudgetExceeded) else "子任务未完成：" + type(exc).__name__
        )
    finally:
        run.release_worker(task["id"])
        db.close()
    if not seen and not gaps:
        gaps.append("在本任务范围内未找到可定位的证据")
    if not findings and seen and not fixed:
        gaps.append("子任务只返回了已读取原文，综合时需直接核对")
    return {
        "task": task["id"],
        "goal": task["goal"],
        "deliverable": task["deliverable"],
        "findings": findings,
        "evidence_ids": seen,
        "gaps": gaps,
        "status": status if seen else "insufficient",
        "read_papers": sorted(read),
    }
