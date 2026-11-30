"""Compare direct DeepSeek, basic RAG, and full ResearchWiki on a fixed QASPER slice.

The question list extends benchmarks/qasper.py: at most two questions from each
dev paper, original six papers first, then the remaining ids in sorted order.
Workspaces are created outside the repository. Scores are written only after
the corresponding run finishes.
"""
import argparse
import json
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "benchmarks"))

from qasper import (DEV_SHA256, PAPERS, answer_text, covered_paragraphs, iter_questions,
                    paper_text, token_f1)
from researchwiki.app import ingest
from researchwiki.config import load_config
from researchwiki.index.database import Database
from researchwiki.llm.client import LLMClient
from researchwiki.qa.engine import answer_with_metadata
from researchwiki.qa.query import plan_question
from researchwiki.qa.retrieval import retrieve_plan
from researchwiki.qa.verification import CITATION, answer_body


DIRECT_SYSTEM = (
    "Answer the question about the named paper from your own knowledge. "
    "No paper text is provided. Reply in English with a concise factual answer. "
    "If you do not know a paper-specific fact, say that you cannot determine it. "
    "Do not invent citations, measurements, or sources."
)
LABELS = {
    "direct": "DeepSeek 直接回答",
    "basic_rag": "基础 RAG",
    "researchwiki": "ResearchWiki",
}


class UsageClient(LLMClient):
    def __init__(self, config):
        super().__init__(config)
        self.usage_totals = {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    def _count(self):
        usage = (self.last_response_meta or {}).get("usage") or {}
        self.usage_totals["requests"] += 1
        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
            value = usage.get(key)
            if type(value) is int:
                self.usage_totals[key] += value

    def generate(self, *args, **kwargs):
        try:
            return super().generate(*args, **kwargs)
        finally:
            self._count()

    def stream_generate(self, *args, **kwargs):
        try:
            yield from super().stream_generate(*args, **kwargs)
        finally:
            self._count()


def rouge_tokens(text):
    import re
    return re.findall(r"\w+", str(text).lower())


def lcs_length(left, right):
    if not left or not right:
        return 0
    previous = [0] * (len(right) + 1)
    for token in left:
        current = [0]
        for index, other in enumerate(right, 1):
            current.append(previous[index - 1] + 1 if token == other else max(previous[index], current[-1]))
        previous = current
    return previous[-1]


def rouge_l(prediction, reference):
    """ROUGE-L F1. English word tokens; WeKnora reports this F-score for generation."""
    predicted, gold = rouge_tokens(prediction), rouge_tokens(reference)
    if not predicted or not gold:
        return 0.0
    overlap = lcs_length(predicted, gold)
    precision, recall = overlap / len(predicted), overlap / len(gold)
    return 2 * precision * recall / (precision + recall) if precision + recall else 0.0


def utc_now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def load_dataset(path):
    raw = path.read_bytes()
    digest = __import__("hashlib").sha256(raw).hexdigest()
    if digest != DEV_SHA256:
        raise ValueError("Expected the unmodified QASPER v0.3 dev JSON")
    return json.loads(raw)


def selection_records(dataset, limit):
    records = []
    for index, (paper_id, question) in enumerate(iter_questions(dataset, limit), 1):
        records.append({
            "index": index,
            "paper": paper_id,
            "question_id": question["question_id"],
            "question": question["question"],
            "title": dataset[paper_id].get("title") or "",
            "reference_answers": [answer_text(item["answer"]) for item in question["answers"]],
        })
    return records


def repo_fingerprint(repo):
    found = {}
    for relative in ("data/researchwiki.db", "wiki/manifest.json"):
        path = repo / relative
        if path.exists():
            stat = path.stat()
            found[relative] = {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns}
    return found


def assert_outside(repo, workspace):
    repo, workspace = repo.resolve(), workspace.resolve()
    if workspace == repo or repo in workspace.parents or workspace in repo.parents:
        raise SystemExit("Refusing to create the evaluation workspace inside or above the repository.")
    return workspace


def prepare_config(root, project):
    root.mkdir(parents=True, exist_ok=True)
    config = load_config(root)
    config.llm = dict(project.llm)
    config.wiki["language"] = "en"
    config.retrieval["query_rewrite"] = False
    config.retrieval["evidence_selection"] = False
    config.retrieval["vector"]["enabled"] = False
    config.retrieval["rerank"]["enabled"] = False
    config.qa["paper_reading"] = "off"
    return config


def answer_context(config):
    return {
        **config.retrieval,
        "top_k": 5,
        "wiki_language": "en",
        "answer_policy": "augmented",
        "qa_variant": config.qa.get("augmented_variant", "B3"),
        "allow_general_knowledge": True,
        "strict_paper_facts": True,
        "citation_repair_attempts": int(config.qa.get("citation_repair_attempts", 1)),
        "fallback_strategy": config.qa.get("fallback_strategy", "model"),
        "compact_review": False,
    }


def published_answer(result):
    text = CITATION.sub("", answer_body(str(result.get("answer") or ""))).strip()
    if text:
        return text
    return " ".join(str(item.get("text") or "") for item in result.get("claims") or []).strip()


def reference_answers(annotations):
    return [item["answer"] for item in annotations]


def score_answer(prediction, annotations):
    references = [answer_text(item) for item in reference_answers(annotations)]
    return (
        max((token_f1(prediction, reference) for reference in references), default=0.0),
        max((rouge_l(prediction, reference) for reference in references), default=0.0),
    )


def score_retrieval(ranked, paragraphs, annotations):
    spans = [span for row in ranked for span in row.get("sources") or []]
    predicted = covered_paragraphs(spans, paragraphs)
    corpus = {item[2] for item in paragraphs}
    gold = []
    for annotation in reference_answers(annotations):
        evidence = {span.strip() for span in annotation.get("evidence") or [] if isinstance(span, str) and span.strip()}
        if evidence and evidence <= corpus:
            gold.append(evidence)
    recall = max((len(predicted & item) / len(item) for item in gold), default=None)
    return recall, len(predicted), len(gold)


def source_status(config, source_id):
    extraction_path = config.root / "data" / "extractions" / (source_id + ".json")
    manifest_path = config.wiki_root / "manifest.json"
    claims_path = config.root / "data" / "claims" / (source_id + ".json")
    mode = ""
    if extraction_path.is_file():
        mode = str(json.loads(extraction_path.read_text(encoding="utf-8")).get("extraction_mode") or "")
    pages = []
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        pages = [page for page in manifest.get("pages") or [] if source_id in (page.get("sources") or [])]
    summary = {}
    if claims_path.is_file():
        summary = json.loads(claims_path.read_text(encoding="utf-8")).get("summary") or {}
    return {
        "extraction_mode": mode,
        "paper_pages": sum(page.get("type") == "paper" for page in pages),
        "entity_pages": sum(page.get("type") != "paper" for page in pages),
        "page_titles": [page.get("title") for page in pages],
        "claim_summary": summary,
    }


def ready(config, source_id, quality):
    status = source_status(config, source_id)
    if status["paper_pages"] < 1:
        return False
    if quality == "basic":
        return status["extraction_mode"] == "basic"
    return status["extraction_mode"] == "deep"


def safe_error(exc, secret):
    text = type(exc).__name__ + ": " + str(exc)
    if secret and secret in text:
        text = text.replace(secret, "[redacted]")
    return text[:500]


def usage_snapshot(client):
    return dict(client.usage_totals)


def usage_delta(client, before):
    after = usage_snapshot(client)
    return {key: after[key] - before.get(key, 0) for key in after}


def add_usage(report, name, delta):
    current = (report.setdefault("usage", {}).get(name) or {})
    report["usage"][name] = {
        key: int(current.get(key) or 0) + int(delta.get(key) or 0)
        for key in ("requests", "prompt_tokens", "completion_tokens", "total_tokens")
    }


def save_report(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def upsert_case(report, case):
    key = (case["system"], case["question_id"])
    for index, old in enumerate(report["cases"]):
        if (old.get("system"), old.get("question_id")) == key:
            report["cases"][index] = case
            return
    report["cases"].append(case)


def done_keys(report):
    return {(case.get("system"), case.get("question_id")) for case in report["cases"] if case.get("scored")}


def mean(values):
    present = [value for value in values if value is not None]
    if not present:
        return {"n": 0, "mean": None}
    return {"n": len(present), "mean": round(sum(present) / len(present), 4)}


def summarize(report):
    metrics = {}
    for system in LABELS:
        rows = [case for case in report["cases"] if case.get("system") == system and case.get("scored")]
        metrics[system] = {
            "scored": len(rows),
            "recall_at_5": mean([case.get("recall_at_5") for case in rows]),
            "answer_f1": mean([case.get("answer_f1") for case in rows]),
            "rouge_l": mean([case.get("rouge_l") for case in rows]),
        }
    report["metrics"] = metrics
    return metrics


def fmt(value):
    return "—" if value is None else f"{value:.4f}"


def write_summary(report, path):
    metrics = summarize(report)
    questions = {item["question_id"]: item for item in report["questions"]}
    lines = [
        "# QASPER 20 题对照",
        "",
        f"生成时间：{report.get('finished_at') or utc_now()}。模型：`{report.get('provider')}` / `{report.get('model')}`。",
        f"数据集 SHA-256：`{report['dataset_sha256']}`。题目在运行前按固定规则选出，共 {len(report['questions'])} 题。",
        "",
        "## 做法",
        "",
        "- 选题沿用 `benchmarks/qasper.py`：QASPER v0.3 dev，每篇最多 2 题；先保留原来的 6 篇，再按论文 ID 排序续取，直到 20 题。历史 11 题是这条规则在第 11 题处截断的结果。",
        "- 三组使用同一个生成模型和同一批论文。直接回答只收到论文标题和问题，不接收正文。基础 RAG 与 ResearchWiki 都把该题限制在它所属的那一篇论文里检索。",
        "- 基础 RAG 只做离线 basic 导入，按原文片段取前 5 条。ResearchWiki 用 standard 深读并编译 Wiki 页面，再按原文与已支持论断混合取前 5 条。",
        "- 两组检索回答使用同一套回答过程（augmented，B3，英文）。英文是为了让 Answer F1 和 ROUGE-L 能与英文参考答案比较。",
        "- Recall@5 沿用现有 QASPER 脚本：前 5 条证据的原文区间与标注段落重合至少 40 个字符（短段落则需覆盖全段），多个标注取最高召回。直接回答没有检索，这项不计算。",
        "- Answer F1 是现有脚本的词元 F1（小写、去标点、去掉 a/an/the），多个参考答案取最高。ROUGE-L 是词级最长公共子序列的 F1，多个参考答案取最高，对应 WeKnora 生成指标里的 ROUGE-L F 值；中文分词路径不用于这组英文题。",
        "- 向量、重排和查询改写关闭。没有另做消融。工作目录在仓库外，现有资料库只做了修改时间核对。",
        "",
        "## 汇总",
        "",
        "| 系统 | 已评分题数 | Recall@5 | Answer F1 | ROUGE-L |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for system, label in LABELS.items():
        item = metrics[system]
        recall = item["recall_at_5"]
        recall_cell = "—" if system == "direct" else f"{fmt(recall['mean'])} (n={recall['n']})"
        lines.append(
            f"| {label} | {item['scored']} | {recall_cell} | "
            f"{fmt(item['answer_f1']['mean'])} (n={item['answer_f1']['n']}) | "
            f"{fmt(item['rouge_l']['mean'])} (n={item['rouge_l']['n']}) |"
        )
    lines.extend(["", "## 逐题", "",
                  "| # | 论文 | 系统 | Recall@5 | Answer F1 | ROUGE-L | 状态 |",
                  "| ---: | --- | --- | ---: | ---: | ---: | --- |"])
    order = {key: index for index, key in enumerate(LABELS)}
    cases = sorted(report["cases"], key=lambda case: (
        questions.get(case["question_id"], {}).get("index", 10**6), order.get(case["system"], 9)))
    for case in cases:
        item = questions.get(case["question_id"], {})
        status = case.get("mode") or ""
        if case.get("error"):
            status = case["error"]
        elif case.get("fallback_reason"):
            status = str(case["fallback_reason"])
        status = status.replace("|", "/").replace("\n", " ")
        lines.append(
            f"| {item.get('index', '')} | {case.get('paper', '')} | {LABELS.get(case['system'], case['system'])} | "
            f"{fmt(case.get('recall_at_5'))} | {fmt(case.get('answer_f1'))} | {fmt(case.get('rouge_l'))} | {status} |"
        )
    lines.extend(["", "## 题目", ""])
    for item in report["questions"]:
        question = item["question"].replace("\n", " ")
        lines.append(f"{item['index']}. `{item['paper']}` {item['question_id']}: {question}")
    papers = report.get("papers") or {}
    if papers.get("researchwiki"):
        lines.extend(["", "## ResearchWiki 页面", "",
                      "| 论文 | 抽取模式 | 论文页 | 实体页 | 论断摘要 |",
                      "| --- | --- | ---: | ---: | --- |"])
        for item in papers["researchwiki"]:
            status = item.get("status") or {}
            detail = item.get("error") or json.dumps(status.get("claim_summary") or {}, ensure_ascii=False)
            lines.append(
                f"| {item['paper']} | {status.get('extraction_mode') or '—'} | "
                f"{status.get('paper_pages', 0)} | {status.get('entity_pages', 0)} | "
                f"{str(detail).replace('|', '/')} |"
            )
    usage = report.get("usage") or {}
    if usage:
        lines.extend(["", "## 用量", "", "| 阶段 | 请求 | prompt tokens | completion tokens | total tokens |",
                      "| --- | ---: | ---: | ---: | ---: |"])
        for name, item in usage.items():
            lines.append(
                f"| {name} | {item.get('requests', 0)} | {item.get('prompt_tokens', 0)} | "
                f"{item.get('completion_tokens', 0)} | {item.get('total_tokens', 0)} |"
            )
    fingerprint = report.get("repository_fingerprint") or {}
    lines.extend(["", "## 现有资料库", "",
                  f"运行前：`{json.dumps(fingerprint.get('before') or {}, ensure_ascii=False)}`",
                  "",
                  f"运行后：`{json.dumps(fingerprint.get('after') or {}, ensure_ascii=False)}`",
                  "",
                  "两次记录一致表示本轮没有改写仓库里的数据库和 Wiki 清单。",
                  "",
                  "这 20 题各系统只生成一次。召回和词面重合不能说明科学结论为真，也不能外推到整个 QASPER。",
                  ""])
    path.write_text("\n".join(lines), encoding="utf-8")


def self_check(dataset):
    old = []
    for paper_id in PAPERS:
        if len(old) >= 11:
            break
        for question in dataset[paper_id]["qas"][:2]:
            if len(old) >= 11:
                break
            old.append(question["question_id"])
    current = [question["question_id"] for _, question in iter_questions(dataset, 11)]
    if old != current:
        raise SystemExit("The 11-question slice changed.")
    selected = iter_questions(dataset, 20)
    if len(selected) != 20:
        raise SystemExit("Expected 20 questions, got " + str(len(selected)))
    if abs(rouge_l("alpha beta gamma", "alpha beta gamma") - 1) > 1e-9:
        raise SystemExit("ROUGE-L identity failed")
    if abs(rouge_l("alpha beta", "alpha gamma") - 0.5) > 1e-9:
        raise SystemExit("ROUGE-L partial overlap failed")
    if token_f1("Yes", "Yes") != 1:
        raise SystemExit("Answer F1 identity failed")
    papers = []
    for paper_id, _ in selected:
        if paper_id not in papers:
            papers.append(paper_id)
    print(json.dumps({"questions": 20, "papers": papers, "first_11_unchanged": True}, ensure_ascii=False))


def ingest_corpus(config, texts, quality, label, client, report, output, secret):
    built = []
    for paper_id, text in texts.items():
        source = config.root / "sources" / (paper_id + ".md")
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(text, encoding="utf-8")
        source_id = __import__("hashlib").sha256(source.read_bytes()).hexdigest()
        started = time.monotonic()
        print(f"ingest {quality} {paper_id} chars={len(text)}", flush=True)
        if ready(config, source_id, quality):
            status = source_status(config, source_id)
            print(f"reuse {quality} {paper_id} mode={status['extraction_mode']}", flush=True)
        else:
            error = None
            for attempt in (1, 2):
                try:
                    ingest(config, source, quality_mode=quality, llm_client=client if quality == "standard" else None)
                    error = None
                    break
                except Exception as exc:
                    error = exc
                    print(f"ingest failed {paper_id} attempt {attempt}: {safe_error(exc, secret)}", flush=True)
            if error is not None:
                built.append({"paper": paper_id, "source_id": source_id, "error": safe_error(error, secret),
                              "elapsed_seconds": round(time.monotonic() - started, 3)})
                continue
            status = source_status(config, source_id)
            if not ready(config, source_id, quality):
                built.append({"paper": paper_id, "source_id": source_id, "error": "wiki page was not built",
                              "status": status, "elapsed_seconds": round(time.monotonic() - started, 3)})
                report.setdefault("papers", {})[label] = list(built)
                save_report(output, report)
                continue
        built.append({"paper": paper_id, "source_id": source_id, "status": source_status(config, source_id),
                      "elapsed_seconds": round(time.monotonic() - started, 3)})
        report.setdefault("papers", {})[label] = list(built)
        save_report(output, report)
    report.setdefault("papers", {})[label] = built
    save_report(output, report)
    return {item["paper"]: item["source_id"] for item in built if not item.get("error")}


def answer_questions(system, questions, annotations, paragraphs, source_ids, database, config, client,
                     context, report, output, secret, scope=None):
    finished = done_keys(report)
    for item in questions:
        if (system, item["question_id"]) in finished:
            continue
        started = time.monotonic()
        case = {"system": system, "paper": item["paper"], "question_id": item["question_id"], "scored": False}
        try:
            if system == "direct":
                prediction = client.generate(
                    DIRECT_SYSTEM,
                    "Paper title: " + item["title"] + "\n\nQuestion: " + item["question"],
                    temperature=0.2,
                ).strip()
                f1, rouge = score_answer(prediction, annotations[item["question_id"]]["answers"])
                case.update(prediction=prediction, answer_f1=f1, rouge_l=rouge, recall_at_5=None,
                            mode="direct", scored=True)
            else:
                plan = plan_question(item["question"])
                ranked = retrieve_plan(config, database, plan, 5, scope, [source_ids[item["paper"]]])
                recall, predicted_count, gold_sets = score_retrieval(
                    ranked, paragraphs[item["paper"]], annotations[item["question_id"]]["answers"])
                result = answer_with_metadata(item["question"], ranked, client, context)
                prediction = published_answer(result)
                f1, rouge = score_answer(prediction, annotations[item["question_id"]]["answers"])
                case.update(prediction=prediction, answer_f1=f1, rouge_l=rouge, recall_at_5=recall,
                            retrieved_paragraphs=predicted_count, gold_sets=gold_sets,
                            mode=result.get("mode"), fallback_reason=result.get("fallback_reason"), scored=True)
        except Exception as exc:
            case["error"] = safe_error(exc, secret)
            case["traceback"] = traceback.format_exc(limit=2)[-500:]
            print(f"error {system} {item['question_id']}: {case['error']}", flush=True)
        case["elapsed_seconds"] = round(time.monotonic() - started, 3)
        upsert_case(report, case)
        summarize(report)
        save_report(output, report)
        print(
            f"{system} {item['index']}/20 {item['paper']} "
            f"R={fmt(case.get('recall_at_5'))} F1={fmt(case.get('answer_f1'))} RL={fmt(case.get('rouge_l'))}",
            flush=True,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--provider-config", type=Path, default=ROOT)
    parser.add_argument("--workspace", type=Path, default=Path("/tmp/rw-qasper-compare-20261130"))
    parser.add_argument("--output", type=Path, default=ROOT / "benchmarks/results/qasper-compare-20-20261130.json")
    parser.add_argument("--self-check", action="store_true")
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("limit must be a positive integer")
    dataset = load_dataset(args.dataset)
    if args.self_check:
        self_check(dataset)
        return
    repo = ROOT
    workspace = assert_outside(repo, args.workspace)
    project = load_config(args.provider_config)
    client = UsageClient(dict(project.llm))
    if not client.enabled:
        raise SystemExit("No configured DeepSeek credential.")
    secret = client.api_key
    questions = selection_records(dataset, args.limit)
    if len(questions) != args.limit:
        raise SystemExit(f"Selection produced {len(questions)} questions, expected {args.limit}.")
    report = {"dataset_sha256": DEV_SHA256, "created_at": utc_now(), "questions": questions, "cases": [],
              "papers": {}, "usage": {}}
    if args.output.exists():
        existing = json.loads(args.output.read_text(encoding="utf-8"))
        if existing.get("dataset_sha256") != DEV_SHA256 or [item["question_id"] for item in existing.get("questions") or []] != [item["question_id"] for item in questions]:
            raise SystemExit("Existing output belongs to a different question list. Refusing to mix results.")
        report = existing
    report["provider"] = client.provider
    report["model"] = client.model
    fingerprint = dict(report.get("repository_fingerprint") or {})
    fingerprint.setdefault("before", repo_fingerprint(repo))
    report["repository_fingerprint"] = fingerprint
    save_report(args.output, report)
    before_probe = usage_snapshot(client)
    probe = client.generate("Reply with the single word ok.", "ping", temperature=0)
    report["usage"]["connectivity_check"] = usage_delta(client, before_probe)
    report["connectivity_check"] = {"received_text": bool(str(probe).strip())}
    save_report(args.output, report)
    print("model", client.provider, client.model, "questions", len(questions), flush=True)

    annotations = {}
    texts = {}
    paragraphs = {}
    for item in questions:
        paper = dataset[item["paper"]]
        annotations[item["question_id"]] = next(
            question for question in paper["qas"] if question["question_id"] == item["question_id"])
        if item["paper"] not in texts:
            texts[item["paper"]], paragraphs[item["paper"]] = paper_text(paper)

    before = usage_snapshot(client)
    answer_questions("direct", questions, annotations, paragraphs, {}, None, None, client, None,
                     report, args.output, secret)
    add_usage(report, "direct", usage_delta(client, before))
    save_report(args.output, report)
    write_summary(report, args.output.with_suffix(".md"))

    basic = prepare_config(workspace / "basic", project)
    before = usage_snapshot(client)
    basic_ids = ingest_corpus(basic, texts, "basic", "basic", client, report, args.output, secret)
    add_usage(report, "basic_ingest", usage_delta(client, before))
    context = answer_context(basic)
    database = Database(basic.db_path)
    try:
        before = usage_snapshot(client)
        answerable = [item for item in questions if item["paper"] in basic_ids]
        answer_questions("basic_rag", answerable, annotations, paragraphs, basic_ids, database, basic,
                         client, context, report, args.output, secret, scope="raw")
        for item in questions:
            if item["paper"] not in basic_ids and ("basic_rag", item["question_id"]) not in done_keys(report):
                upsert_case(report, {"system": "basic_rag", "paper": item["paper"], "question_id": item["question_id"],
                                     "scored": False, "error": "basic import failed"})
        add_usage(report, "basic_rag", usage_delta(client, before))
        save_report(args.output, report)
        write_summary(report, args.output.with_suffix(".md"))
    finally:
        database.close()

    full = prepare_config(workspace / "researchwiki", project)
    before = usage_snapshot(client)
    full_ids = ingest_corpus(full, texts, "standard", "researchwiki", client, report, args.output, secret)
    add_usage(report, "researchwiki_ingest", usage_delta(client, before))
    wiki_rows = report["papers"].get("researchwiki") or []
    if any((item.get("status") or {}).get("extraction_mode") == "basic" for item in wiki_rows):
        raise SystemExit("ResearchWiki arm contains a basic import.")
    database = Database(full.db_path)
    try:
        before = usage_snapshot(client)
        answerable = [item for item in questions if item["paper"] in full_ids]
        answer_questions("researchwiki", answerable, annotations, paragraphs, full_ids, database, full,
                         client, context, report, args.output, secret, scope="hybrid")
        missing = {item["paper"] for item in wiki_rows if item.get("error")}
        for item in questions:
            if item["paper"] in missing and ("researchwiki", item["question_id"]) not in done_keys(report):
                reason = next(row["error"] for row in wiki_rows if row["paper"] == item["paper"])
                upsert_case(report, {"system": "researchwiki", "paper": item["paper"], "question_id": item["question_id"],
                                     "scored": False, "error": reason})
        add_usage(report, "researchwiki", usage_delta(client, before))
    finally:
        database.close()
    report["finished_at"] = utc_now()
    report["repository_fingerprint"]["after"] = repo_fingerprint(repo)
    report["repository_unchanged"] = report["repository_fingerprint"]["before"] == report["repository_fingerprint"]["after"]
    summarize(report)
    save_report(args.output, report)
    write_summary(report, args.output.with_suffix(".md"))
    print(json.dumps(report["metrics"], ensure_ascii=False, indent=2), flush=True)
    if not report["repository_unchanged"]:
        raise SystemExit("Repository database or wiki manifest changed during the run.")


if __name__ == "__main__":
    main()
