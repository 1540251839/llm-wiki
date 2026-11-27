"""Prepare anonymous held-out answers, an independent grading form and outcome tables.

The blind and the identity key should be handed to different readers. Grade
only original-paper statements; a located PDF span alone is not a support vote.
"""

import argparse
from collections import defaultdict
import csv
import hashlib
import json
from pathlib import Path
from statistics import mean


def load_results(directory):
    rows = {}
    for path in sorted(directory.glob("*.json")):
        row = json.loads(path.read_text())
        if not {"case", "arm", "result", "repeat"} <= row.keys():
            continue
        label = hashlib.sha256(("quality-holdout-v1:" + path.name).encode()).hexdigest()[:7].upper()
        if label in rows:
            raise ValueError("Duplicate blind ID")
        rows[label] = row
    return rows


def packet(rows, directory, fixture, label, *, human=False):
    directory.mkdir(exist_ok=True, parents=True)
    blind = ["# 科研问答盲评" if human else "# 引用与要点独立核对"]
    if human:
        blind += [
            "请阅读同题下的各版回答，按是否回答完整、能否清楚识别各论文、证据是否支持给 1–5 分。按每题显示的甲乙丙丁戊顺序记录即可。"
        ]
    mapping = {}
    for case, task in fixture["cases"].items():
        blind.extend(["", "## " + task["question"], ""])
        if not human:
            blind.extend(["评分标准", *["- " + p["meaning"] for p in task["points"]]])
        items = [(k, v) for k, v in sorted(rows.items()) if v["case"] == case]
        for i, (blind_id, row) in enumerate(items):
            key = "甲乙丙丁戊"[i] if human else blind_id
            mapping[case + "-" + key] = (row["arm"], row["repeat"], blind_id)
            blind.extend(["", "### " + key, "", row["result"]["answer"], ""])
            citations = []
            for s in row["result"]["sources"]:
                if not s.get("provenance"):
                    continue
                p = s["provenance"][0]
                line = f"[{s['citation_index']}] {s['title']}，第 {p['page_number']} 页"
                if not human:
                    line += f"（字符 {p['char_start']}–{p['char_end']}）\n\n" + p["evidence_text"]
                citations.append(line)
            blind.extend(citations)
    (directory / (label + ".md")).write_text("\n\n".join(blind) + "\n")
    (directory / (label + ".key.json")).write_text(
        json.dumps(mapping, ensure_ascii=False, indent=2) + "\n"
    )


def summary(rows, ratings):
    groups = defaultdict(list)
    for key, row in rows.items():
        groups[row["arm"]].append((row, ratings.get(key)))
    answer = []
    for arm, trials in groups.items():
        scored = [r for _, r in trials if r is not None]
        runs = [v for v, _ in trials]
        cells = [
            f"{arm}",
            str(len(runs)),
            str(sum(v["context"]["paper_count"] for v in runs)),
            str(sum(sum(v["context"]["anchor_hits"]) for v in runs)),
            f"{sum(sum(r['coverage']) for r in scored)}/{4 * len(scored)}" if scored else "待评",
            f"{mean(r['completeness'] for r in scored):.2f}" if scored else "待评",
        ]
        cells.extend(
            str(sum(v["cost"][k] for v in runs)) for k in ["source_queries", "requests", "tokens"]
        )
        cells.append(f"{mean(v['seconds'] for v in runs):.1f}")
        answer.append("| " + " | ".join(cells) + " |")
    return "\n".join(answer)


def replay_model_budget(row, budget):
    """Test if recorded completions fit lower reservations in their observed order."""
    calls = row["cost"].get("call_trace", [])
    if not calls or any("dispatch_s" not in c or c.get("reported_tokens") is None for c in calls):
        return None
    spent = held = started = 0
    reservations = {}
    order = sorted(
        [(c["dispatch_s"], "start", i) for i, c in enumerate(calls)]
        + [(c["finish_s"], "settle", i) for i, c in enumerate(calls)]
    )
    for _, kind, i in order:
        c = calls[i]
        if kind == "settle":
            held -= reservations.pop(i)
            spent += c["reported_tokens"]
            continue
        ceiling = budget["requests"]
        tokens = budget["tokens"]
        if c["stage"] not in {"normal", "final"}:
            reports = c.get("other_submissions_reserved", 0)
            ceiling -= 3 + reports
            per_report = tokens // (4 * max(1, c.get("workers", 0)))
            tokens = tokens * 2 // 3 - reports * per_report
        remaining = tokens - spent - held - c["prompt_upper_bound"]
        output = min(c["output_limit"], remaining)
        if started >= ceiling or output < 1 or output < (c["reported_completion"] or c["output_limit"]):
            return {"calls_fitting": started, "first_unreplayable_stage": c["stage"]}
        started += 1
        reservations[i] = c["prompt_upper_bound"] + output
        held += reservations[i]
    return {"calls_fitting": started, "first_unreplayable_stage": None}


def human_ratings(path, directory):
    """Apply reader scores only to the exact first-round packet they evaluated."""
    data = json.loads(path.read_text())
    packet_file = directory / "科研问答人工盲评.md"
    key_file = directory / "科研问答人工盲评.key.json"
    for file, field in ((packet_file, "packet_sha256"), (key_file, "key_sha256")):
        if hashlib.sha256(file.read_bytes()).hexdigest() != data[field]:
            raise ValueError("Reader scores refer to a different blind packet")
    mapping = json.loads(key_file.read_text())
    ratings = {}
    for case, values in data["scores"].items():
        if len(values) != len(data["order"]):
            raise ValueError("Missing or extra scores in a question")
        for label, score in zip(data["order"], values):
            _, repeat, blind_id = mapping[f"{case}-{label}"]
            if repeat != 1 or type(score) is not int or not 1 <= score <= 5:
                raise ValueError("Invalid first-round reader score")
            ratings[blind_id] = score
    if len(ratings) != len(mapping):
        raise ValueError("Incomplete reader scores")
    return ratings


def export_trials(rows, ratings, reader_scores, path, low_budget):
    """A shareable per-trial ledger containing counts, without paper text or model payloads."""
    with path.open("w", newline="") as handle:
        writer = None
        for key, row in sorted(rows.items(), key=lambda p: (p[1]["arm"], p[1]["case"], p[1]["repeat"])):
            reply, cost = row["result"], row["cost"]
            grade = ratings.get(key, {})
            plan = reply.get("research_plan", {})
            followup = plan.get("followup", {})
            replay = replay_model_budget(row, low_budget) or {}
            coverage = reply.get("research_coverage")
            packed_papers = (
                sum(bool(p["context_citations"]) for p in coverage["papers"])
                if coverage else row["context"]["paper_count"]
            )
            entry = {
                "case": row["case"],
                "arm": row["arm"],
                "repeat": row["repeat"],
                "mode": reply["mode"],
                "request_cap": row["budget"]["requests"],
                "token_cap": row["budget"]["tokens"],
                "queries": cost["source_queries"],
                "tools": cost["tools"],
                "reads": cost["reads"],
                "requests": cost["requests"],
                "charged_tokens": cost["tokens"],
                "calls_without_reported_usage": cost["usage_missing"],
                "seconds": row["seconds"],
                "research_tasks": len(plan.get("tasks", [])),
                "parallel": bool(plan.get("parallel")),
                "followup": followup.get("strategy", ""),
                "followup_new_to_task": followup.get("new_to_task", ""),
                "retrieved_gold": sum(row["registry"]["anchor_hits"]) if row["registry"] else "",
                "packed_papers": packed_papers,
                "packed_items": reply.get("context", {}).get("pages_included", len(reply["sources"])),
                "returned_card_gold": sum(row["context"]["anchor_hits"]),
                "returned_card_papers": row["context"]["paper_count"],
                "located_spans": row["context"]["valid_spans"],
                "total_spans": row["context"]["span_count"],
                "explained_gold": sum(grade["coverage"]) if grade else "",
                "explained_papers": sum(any(grade["coverage"][i:i+2]) for i in (0, 2)) if grade else "",
                "independent_completeness": grade.get("completeness", ""),
                "human_score": reader_scores.get(key, ""),
                "low_budget_fitting_calls": replay.get("calls_fitting", ""),
                "low_budget_first_failure": replay.get("first_unreplayable_stage", ""),
            }
            if writer is None:
                writer = csv.DictWriter(handle, fieldnames=entry.keys(), lineterminator="\n")
                writer.writeheader()
            writer.writerow(entry)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ratings", type=Path)
    parser.add_argument("--human-ratings", type=Path, help="Scores from the reader of this exact blind packet")
    parser.add_argument("--ledger", type=Path, help="Write per-run costs and aggregate-safe quality data")
    parser.add_argument("--csv", type=Path, help="Write a compact public ledger without paper text")
    args = parser.parse_args()
    f = json.loads(Path(__file__).with_name("quality_trials_fixture.json").read_text())
    rows = load_results(args.results)
    packet(rows, args.output, f, "独立逐项核查")
    human = {
        key: row
        for key, row in rows.items()
        if row["arm"] in {"A", "B", "C", "D", "E"} and row["repeat"] == 1
    }
    if len(human) == 10:
        packet(human, args.output, f, "科研问答人工盲评", human=True)
    elif args.human_ratings:
        parser.error("Reader scores require the ten original first-round A–E answers")
    ratings = json.loads(args.ratings.read_text()) if args.ratings else {}
    reader_scores = human_ratings(args.human_ratings, args.output) if args.human_ratings else {}
    print(summary(rows, ratings))
    if args.ledger or args.csv:
        if __package__:
            from .quality_trials import LOW_BUDGET
        else:
            from quality_trials import LOW_BUDGET

    if args.csv:
        export_trials(rows, ratings, reader_scores, args.csv, LOW_BUDGET)
    if args.ledger:
        ledger = []
        for key, row in sorted(
            rows.items(), key=lambda kv: (kv[1]["arm"], kv[1]["case"], kv[1]["repeat"])
        ):
            item = {
                k: row[k]
                for k in (
                    "case",
                    "repeat",
                    "arm",
                    "registry",
                    "context",
                    "cited",
                    "seconds",
                    "budget",
                    "context_chars",
                    "model",
                )
            }
            item["cost"] = {k: v for k, v in row["cost"].items() if k != "call_trace"}
            item["answer_mode"] = row["result"]["mode"]
            item["quality"] = ratings.get(key)
            item["human_score"] = reader_scores.get(key)
            item["low_model_budget_replay"] = replay_model_budget(row, LOW_BUDGET)
            ledger.append(item)
        args.ledger.write_text(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
