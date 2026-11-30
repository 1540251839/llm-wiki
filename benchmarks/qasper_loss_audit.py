"""Cross the frozen QASPER contexts with the two answer procedures.

D0/D1 share one raw-context snapshot. D2/D3 share one hybrid snapshot.
Gold paragraphs are a diagnostic context only and are not retrieved.
"""
import json
import sys
import time
import traceback
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "benchmarks"))

from qasper import covered_paragraphs, paper_text
from qasper_compare import (answer_context, load_dataset, published_answer, rouge_l,
                            safe_error, score_answer, score_retrieval)
from researchwiki.config import load_config
from researchwiki.index.database import Database
from researchwiki.llm.client import LLMClient
from researchwiki.qa.engine import answer_with_metadata
from researchwiki.qa.query import plan_question
from researchwiki.qa.retrieval import retrieve_plan


FOCUS = {5, 8, 17, 18}
WORKSPACE = Path("/tmp/rw-qasper-compare-20261130")
QUESTIONS = ROOT / "benchmarks/results/qasper-compare-20-20261130.json"


class RecordingClient(LLMClient):
    def __init__(self, config):
        super().__init__(config)
        self.last_raw = ""

    def generate(self, *args, **kwargs):
        text = super().generate(*args, **kwargs)
        self.last_raw = text
        return text

    def stream_generate(self, *args, **kwargs):
        parts = []
        try:
            for part in super().stream_generate(*args, **kwargs):
                parts.append(part)
                yield part
        finally:
            self.last_raw = "".join(parts)


def basic_context(config):
    return {**config.retrieval, "top_k": 5, "wiki_language": "en"}


def gold_items(paragraphs, annotations, source_id):
    located = {(start, end, text) for start, end, text in paragraphs}
    by_text = {text: (start, end) for start, end, text in located}
    items, seen = [], set()
    for annotation in annotations:
        for evidence in annotation["answer"].get("evidence") or []:
            text = evidence.strip()
            if text in seen or text not in by_text:
                continue
            seen.add(text)
            start, end = by_text[text]
            items.append({
                "retrieval_key": "gold:" + str(len(items)),
                "evidence_type": "raw_excerpt",
                "verification_status": "raw_excerpt",
                "title": "Gold paragraph",
                "content": text,
                "retrieval_signals": ["gold_diagnostic"],
                "sources": [{
                    "source_id": source_id,
                    "page_number": 1,
                    "char_start": start,
                    "char_end": end,
                    "evidence_text": text,
                    "quote": text,
                    "source_hash_verified": True,
                    "locator": "gold:" + str(start) + "-" + str(end),
                }],
            })
    return items


def snapshot(rows, paragraphs, annotations):
    brief = []
    for index, row in enumerate(rows, 1):
        spans = row.get("sources") or []
        hit = bool(covered_paragraphs(spans, paragraphs) & {
            text for annotation in annotations for text in annotation["answer"].get("evidence") or []})
        span = spans[0] if spans else {}
        brief.append({
            "rank": index,
            "type": row.get("evidence_type"),
            "key": row.get("retrieval_key"),
            "score": row.get("ranking_score"),
            "details": row.get("ranking_details"),
            "signals": row.get("retrieval_signals"),
            "expansion": (row.get("expansion") or {}).get("kind"),
            "char_start": span.get("char_start"),
            "char_end": span.get("char_end"),
            "gold_overlap": hit,
            "excerpt": str(row.get("content") or "")[:240],
        })
    return brief


def load_report(path):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"cases": []}


def save(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def main():
    output = ROOT / "benchmarks/results/qasper-loss-audit-20261130.json"
    frozen = json.loads(QUESTIONS.read_text(encoding="utf-8"))
    dataset = load_dataset(Path("/tmp/qasper-dev-v0.3.json"))
    project = load_config(ROOT)
    client = RecordingClient(dict(project.llm))
    if not client.enabled:
        raise SystemExit("No configured model")
    secret = client.api_key
    basic = load_config(WORKSPACE / "basic")
    wiki = load_config(WORKSPACE / "researchwiki")
    for config in (basic, wiki):
        config.wiki["language"] = "en"
        config.retrieval["vector"]["enabled"] = False
        config.retrieval["rerank"]["enabled"] = False
        config.retrieval["query_rewrite"] = False
        config.qa["paper_reading"] = "off"
    report = load_report(output)
    report["frozen_commit"] = "9db5fb8720dffa0638572e87188fd7d5437bfdb4"
    report.setdefault("cases", [])
    done = {(case["condition"], case["question_id"]) for case in report["cases"] if case.get("scored")}
    paragraphs, annotations = {}, {}
    for item in frozen["questions"]:
        paper = dataset[item["paper"]]
        annotations[item["question_id"]] = next(row for row in paper["qas"] if row["question_id"] == item["question_id"])
        if item["paper"] not in paragraphs:
            _, paragraphs[item["paper"]] = paper_text(paper)
    basic_db, wiki_db = Database(basic.db_path), Database(wiki.db_path)
    try:
        ids = {}
        for paper_id in {item["paper"] for item in frozen["questions"]}:
            source = (WORKSPACE / "basic" / "sources" / (paper_id + ".md")).read_bytes()
            ids[paper_id] = __import__("hashlib").sha256(source).hexdigest()
        contexts = basic_context(basic), answer_context(wiki)
        names = ("D0", "D1", "D2", "D3", "D4", "D5")
        for item in frozen["questions"]:
            qid = item["question_id"]
            if all((name, qid) in done for name in names):
                continue
            plan = plan_question(item["question"])
            sid = ids[item["paper"]]
            raw = retrieve_plan(basic, basic_db, deepcopy(plan), 5, "raw", [sid])
            hybrid = retrieve_plan(wiki, wiki_db, deepcopy(plan), 5, "hybrid", [sid])
            gold = gold_items(paragraphs[item["paper"]], annotations[qid]["answers"], sid)
            packs = {
                "D0": (deepcopy(raw), contexts[0]),
                "D1": (deepcopy(raw), contexts[1]),
                "D2": (deepcopy(hybrid), contexts[0]),
                "D3": (deepcopy(hybrid), contexts[1]),
                "D4": (deepcopy(gold), contexts[0]),
                "D5": (deepcopy(gold), contexts[1]),
            }
            focus = item["index"] in FOCUS
            traces = {
                "raw": snapshot(raw, paragraphs[item["paper"]], annotations[qid]["answers"]),
                "hybrid": snapshot(hybrid, paragraphs[item["paper"]], annotations[qid]["answers"]),
                "gold_paragraphs": len(gold),
            } if focus else {"gold_paragraphs": len(gold)}
            for name, (rows, context) in packs.items():
                if (name, qid) in done:
                    continue
                case = {"condition": name, "index": item["index"], "paper": item["paper"],
                        "question_id": qid, "scored": False}
                if focus:
                    case["trace"] = traces
                started = time.monotonic()
                try:
                    recall, predicted, gold_sets = score_retrieval(rows, paragraphs[item["paper"]], annotations[qid]["answers"])
                    result = answer_with_metadata(item["question"], rows, client, context)
                    prediction = published_answer(result)
                    f1, rouge = score_answer(prediction, annotations[qid]["answers"])
                    case.update(scored=True, recall_at_5=recall, answer_f1=f1, rouge_l=rouge,
                                retrieved_paragraphs=predicted, gold_sets=gold_sets,
                                mode=result.get("mode"), fallback_reason=result.get("fallback_reason"),
                                prediction=prediction, unverified=client.last_raw[:4000])
                except Exception as exc:
                    case["error"] = safe_error(exc, secret)
                    case["traceback"] = traceback.format_exc(limit=2)[-400:]
                case["elapsed_seconds"] = round(time.monotonic() - started, 3)
                report["cases"] = [old for old in report["cases"] if (old.get("condition"), old.get("question_id")) != (name, qid)]
                report["cases"].append(case)
                save(output, report)
                print(name, item["index"], "R", case.get("recall_at_5"), "F1", case.get("answer_f1"), "mode", case.get("mode") or case.get("error"), flush=True)
    finally:
        basic_db.close()
        wiki_db.close()
    print("audit complete", len(report["cases"]), flush=True)


if __name__ == "__main__":
    main()
