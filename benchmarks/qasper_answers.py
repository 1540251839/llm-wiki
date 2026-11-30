"""Short-answer generation on a fixed QASPER slice, scored before and after verification.

Every system uses the same answer procedure and output format (`concise_facts`),
so systems differ only in the passages they retrieve. Retrieval reuses the
variants and the on-disk grading cache of qasper_variants.py. Answers are never
cached, so `--runs` measures how much a repeated generation moves the score.
"""
import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "benchmarks"))

from qasper import answer_text, iter_questions, paper_text, token_f1
from qasper_compare import UsageClient, load_dataset, published_answer, rouge_l, safe_error
from qasper_variants import CachedClient, VARIANTS, configure, gold_sets, recall, retrieve
from researchwiki.app import ingest
from researchwiki.config import load_config
from researchwiki.index.database import Database
from researchwiki.qa.engine import answer_with_metadata


def best(prediction, references, metric):
    return max((metric(prediction, reference) for reference in references), default=0.0)


def mean(values):
    values = [value for value in values if value is not None]
    return round(sum(values) / len(values), 4) if values else None


def summarize(rows):
    answered = [row for row in rows if row["status"] == "answered"]
    rejected = [row for row in rows if row["concise_status"] == "rejected_core"]
    # Answers the model actually gave (not its own abstentions) that already matched a reference.
    right_before = [row for row in rows if row["f1_before"] >= 0.5 and row["concise_status"] != "unanswerable"]
    yes_no = [row for row in rows if row["gold_yes_no"]]
    unanswerable = [row for row in rows if row["gold_unanswerable"]]
    return {
        "n": len(rows), "recall_at_5": mean(row["recall_at_5"] for row in rows),
        "answer_f1": mean(row["f1"] for row in rows), "rouge_l": mean(row["rouge_l"] for row in rows),
        "answer_f1_before_verification": mean(row["f1_before"] for row in rows),
        "rouge_l_before_verification": mean(row["rouge_l_before"] for row in rows),
        "answered": len(answered), "model_abstained": sum(row["concise_status"] == "unanswerable" for row in rows),
        "core_rejected": len(rejected), "explanation_removed": sum(row["concise_status"] == "explanation_removed" for row in rows),
        "rejection_reasons": {reason: sum(row["reason"] == reason for row in rejected)
                              for reason in sorted({row["reason"] for row in rejected})},
        "right_before_verification": len(right_before),
        "right_but_rejected": sum(row["concise_status"] == "rejected_core" for row in right_before),
        "answered_f1": mean(row["f1"] for row in answered),
        "yes_no": {"n": len(yes_no), "right": sum(row["prediction"] in row["gold_yes_no"] for row in yes_no),
                   "wrong": sum(row["prediction"] in {"Yes", "No"} and row["prediction"] not in row["gold_yes_no"] for row in yes_no),
                   "abstained": sum(row["prediction"] == "Unanswerable" for row in yes_no)},
        "gold_unanswerable": {"n": len(unanswerable),
                              "abstained": sum(row["prediction"] == "Unanswerable" for row in unanswerable)},
        "unparsed": sum(row["concise_status"] is None for row in rows), "errors": sum(bool(row.get("error")) for row in rows),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--start", type=int, default=1)
    parser.add_argument("--count", type=int, default=20)
    parser.add_argument("--systems", nargs="+", required=True, help="retrieval variants from qasper_variants.py")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--entry", choices=("plan", "product"), default="plan")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--provider-config", type=Path, default=ROOT)
    parser.add_argument("--cache", type=Path, default=Path("/tmp/rw-grading-cache.json"))
    parser.add_argument("--token-cap", type=int, default=700_000)
    args = parser.parse_args()
    workspace = args.workspace.resolve()
    if workspace == ROOT or ROOT in workspace.parents:
        raise SystemExit("Use a workspace outside the repository.")
    unknown = [name for name in args.systems if (name[:-3] if name.endswith("+rr") else name) not in VARIANTS]
    if unknown:
        raise SystemExit("Unknown systems: " + ", ".join(unknown))
    dataset = load_dataset(args.dataset)
    selected = iter_questions(dataset, args.start + args.count - 1)[args.start - 1:]
    if len(selected) != args.count:
        raise SystemExit("The dataset does not have that many questions under the selection rule.")
    settings = dict(load_config(args.provider_config).llm)
    grader = CachedClient(settings, args.cache, args.token_cap)
    answerer = UsageClient(settings)
    if not answerer.enabled:
        raise SystemExit("No configured model.")
    secret = answerer.api_key
    base = load_config(workspace)
    base.wiki["language"] = "en"
    base.llm = {"provider": "offline", "api_key": ""}
    base.retrieval.update(query_rewrite=False, evidence_selection=False)
    base.retrieval["vector"]["enabled"] = False
    base.qa["paper_reading"] = "off"
    sources, paragraphs = {}, {}
    for paper_id in dict.fromkeys(paper for paper, _ in selected):
        text, paragraphs[paper_id] = paper_text(dataset[paper_id])
        path = workspace / "sources" / (paper_id + ".md")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        sources[paper_id] = hashlib.sha256(path.read_bytes()).hexdigest()
    database = Database(base.db_path) if base.db_path.exists() else None
    missing = [paper for paper, sid in sources.items() if database is None or not database.get_source(sid)]
    if database is not None:
        database.close()
    for paper_id in missing:
        ingest(base, workspace / "sources" / (paper_id + ".md"), quality_mode="basic")
    report = json.loads(args.output.read_text(encoding="utf-8")) if args.output.exists() else {"cases": []}
    report.update(dataset_slice={"start": args.start, "count": args.count}, entry=args.entry,
                  answer_format="concise_facts", model=answerer.model)
    done = {(row["system"], row["run"], row["question_id"]) for row in report["cases"] if not row.get("error")}
    database = Database(base.db_path)
    try:
        for system in args.systems:
            config, spec = configure(base, system, grader)
            context = {**config.retrieval, **config.qa, "top_k": spec.get("top_k", 5), "wiki_language": "en",
                       "answer_policy": "augmented", "qa_variant": "B3", "concise_facts": True}
            for offset, (paper_id, question) in enumerate(selected):
                pending = [run for run in range(1, args.runs + 1) if (system, run, question["question_id"]) not in done]
                if not pending:
                    continue
                rows, _ = retrieve(config, spec, database, question["question"], sources[paper_id], args.entry)
                gold = gold_sets(paragraphs[paper_id], question)
                references = [answer_text(item["answer"]) for item in question["answers"]]
                yes_no = sorted({"Yes" if item["answer"]["yes_no"] else "No" for item in question["answers"]
                                 if item["answer"]["yes_no"] is not None})
                for run in pending:
                    if answerer.usage_totals["total_tokens"] + grader.usage["total_tokens"] >= args.token_cap:
                        raise SystemExit("token cap reached")
                    row = {"system": system, "run": run, "index": args.start + offset, "paper": paper_id,
                           "question_id": question["question_id"], "references": references,
                           "gold_yes_no": yes_no, "gold_unanswerable": "Unanswerable" in references,
                           "recall_at_5": recall(rows[:5], paragraphs[paper_id], gold)}
                    started = time.monotonic()
                    try:
                        result = answer_with_metadata(question["question"], [dict(item) for item in rows], answerer, context)
                        concise = result.get("concise") or {}
                        # Without a readable short answer the application falls back to its ordinary answer.
                        prediction = concise.get("answer") or published_answer(result)
                        before = concise.get("unverified_answer") or prediction
                        if concise.get("concise_status") == "unanswerable":
                            before = "Unanswerable"
                        row.update(prediction=prediction, before_verification=before, status=concise.get("status"),
                                   concise_status=concise.get("concise_status"), reason=concise.get("reason"),
                                   core_check=concise.get("core_check"), quote_located=concise.get("quote_located"),
                                   answer_coverage=concise.get("answer_coverage"),
                                   evidence_quote=concise.get("evidence_quote"), explanation=concise.get("explanation"),
                                   removed_explanation=concise.get("removed_explanation"), mode=result.get("mode"),
                                   f1=best(prediction, references, token_f1), rouge_l=best(prediction, references, rouge_l),
                                   f1_before=best(before, references, token_f1),
                                   rouge_l_before=best(before, references, rouge_l))
                    except Exception as exc:
                        row.update(error=safe_error(exc, secret), prediction="", before_verification="", status=None,
                                   concise_status=None, reason="error", f1=0.0, rouge_l=0.0, f1_before=0.0, rouge_l_before=0.0)
                    row["seconds"] = round(time.monotonic() - started, 3)
                    report["cases"] = [old for old in report["cases"] if (old["system"], old["run"], old["question_id"])
                                       != (system, run, question["question_id"])] + [row]
                    report["usage"] = {"answers": dict(answerer.usage_totals), "grading": dict(grader.usage)}
                    args.output.parent.mkdir(parents=True, exist_ok=True)
                    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            for run in range(1, args.runs + 1):
                rows_done = [row for row in report["cases"] if row["system"] == system and row["run"] == run
                             and args.start <= row["index"] < args.start + args.count]
                summary = summarize(rows_done)
                report.setdefault("summary", {}).setdefault(system, {})[str(run)] = summary
                print(system, "run", run, json.dumps({key: summary[key] for key in (
                    "n", "recall_at_5", "answer_f1", "rouge_l", "answer_f1_before_verification", "answered",
                    "model_abstained", "core_rejected", "right_before_verification", "right_but_rejected",
                    "yes_no", "gold_unanswerable", "unparsed", "errors")}), flush=True)
            args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    finally:
        database.close()
    print("usage", json.dumps(report.get("usage")), flush=True)


if __name__ == "__main__":
    main()
