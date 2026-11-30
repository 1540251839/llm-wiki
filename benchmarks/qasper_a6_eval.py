"""Score A6 and concise answers on the frozen 20-question diagnostic set.

Retrieval metrics are local. Generation uses the same concise format for raw and A6.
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

from qasper import paper_text
from qasper_compare import load_dataset, published_answer, safe_error, score_answer, score_retrieval
from researchwiki.config import load_config
from researchwiki.index.database import Database
from researchwiki.llm.client import LLMClient
from researchwiki.qa.engine import answer_with_metadata
from researchwiki.qa.query import plan_question
from researchwiki.qa.retrieval import retrieve_plan


def save(path, report):
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def main():
    output = ROOT / "benchmarks/results/qasper-a6-eval-20261130.json"
    frozen = json.loads((ROOT / "benchmarks/results/qasper-compare-20-20261130.json").read_text(encoding="utf-8"))
    dataset = load_dataset(Path("/tmp/qasper-dev-v0.3.json"))
    project = load_config(ROOT)
    client = LLMClient(dict(project.llm))
    if not client.enabled:
        raise SystemExit("No configured model")
    secret = client.api_key
    wiki = load_config(Path("/tmp/rw-qasper-compare-20261130/researchwiki"))
    wiki.wiki["language"] = "en"
    wiki.retrieval["vector"]["enabled"] = False
    wiki.retrieval["rerank"]["enabled"] = False
    wiki.retrieval["query_rewrite"] = False
    wiki.retrieval["a6_preservation"] = "protect_top3"
    wiki.qa["paper_reading"] = "off"
    wiki.qa["concise_facts"] = True
    context = {**wiki.retrieval, **wiki.qa, "top_k": 5, "wiki_language": "en", "answer_policy": "augmented",
               "qa_variant": "B3", "concise_facts": True}
    report = json.loads(output.read_text(encoding="utf-8")) if output.exists() else {"cases": []}
    done = {(case["system"], case["question_id"]) for case in report["cases"] if case.get("scored")}
    paragraphs, annotations = {}, {}
    for item in frozen["questions"]:
        paper = dataset[item["paper"]]
        annotations[item["question_id"]] = next(row for row in paper["qas"] if row["question_id"] == item["question_id"])
        if item["paper"] not in paragraphs:
            _, paragraphs[item["paper"]] = paper_text(paper)
    db = Database(wiki.db_path)
    try:
        ids = {}
        for paper_id in {item["paper"] for item in frozen["questions"]}:
            source = Path("/tmp/rw-qasper-compare-20261130/basic/sources") / (paper_id + ".md")
            ids[paper_id] = __import__("hashlib").sha256(source.read_bytes()).hexdigest()
        for item in frozen["questions"]:
            plan = plan_question(item["question"])
            sid = ids[item["paper"]]
            packs = {
                "raw": retrieve_plan(wiki, db, deepcopy(plan), 5, "raw", [sid], strategy="A2"),
                "a6": retrieve_plan(wiki, db, deepcopy(plan), 5, "hybrid", [sid], strategy="A6"),
            }
            for system, rows in packs.items():
                if (system, item["question_id"]) in done:
                    continue
                case = {"system": system, "index": item["index"], "paper": item["paper"],
                        "question_id": item["question_id"], "scored": False,
                        "types": [row.get("evidence_type") for row in rows]}
                started = time.monotonic()
                try:
                    recall, predicted, gold_sets = score_retrieval(rows, paragraphs[item["paper"]], annotations[item["question_id"]]["answers"])
                    result = answer_with_metadata(item["question"], rows, client, context)
                    core = ((result.get("concise") or {}).get("answer")) or published_answer(result)
                    f1, rouge = score_answer(core, annotations[item["question_id"]]["answers"])
                    case.update(scored=True, recall_at_5=recall, answer_f1=f1, rouge_l=rouge,
                                retrieved_paragraphs=predicted, gold_sets=gold_sets, mode=result.get("mode"),
                                concise_status=(result.get("concise") or {}).get("concise_status"),
                                prediction=core, full_answer=published_answer(result))
                except Exception as exc:
                    case["error"] = safe_error(exc, secret)
                    case["traceback"] = traceback.format_exc(limit=2)[-400:]
                case["elapsed_seconds"] = round(time.monotonic() - started, 3)
                report["cases"] = [old for old in report["cases"]
                                   if (old.get("system"), old.get("question_id")) != (system, item["question_id"])]
                report["cases"].append(case)
                save(output, report)
                print(system, item["index"], "R", case.get("recall_at_5"), "F1", case.get("answer_f1"),
                      case.get("concise_status") or case.get("error"), flush=True)
    finally:
        db.close()


if __name__ == "__main__":
    main()
