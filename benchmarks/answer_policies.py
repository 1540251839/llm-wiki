"""Freeze A2 retrieval once and replay answer policies against a local paper library.

Snapshots and per-trial logs contain local paper text and prompts. Put them in
an ignored local directory. See benchmarks/README.md for the comparison protocol.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic

import researchwiki

from researchwiki.app import _answer_evidence
from researchwiki.config import load_config
from researchwiki.index.database import Database
from researchwiki.llm.client import LLMClient
from researchwiki.models import StructuredPaper
from researchwiki.parsing.registry import parse_for_paper
from researchwiki.qa.engine import answer_events
from researchwiki.qa.verification import answer_body, normalize_answer_citations, verify_answer

FIXTURE = Path(__file__).with_name("fixtures") / "answer-policies-v1.json"


def fingerprint(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def draft_checks(draft, sources, variant):
    if not draft:
        return []
    if variant in {"B2", "B3", "B4", "B5"} and draft.lstrip().startswith(("{", "```", "[{")):
        from researchwiki.qa.augmented import cited_text, read_statements, requires_source
        try:
            statements = read_statements(draft)
        except ValueError:
            return [{"status": "invalid_structure"}]
        checks = []
        for index, row in enumerate(statements, 1):
            if row["kind"] == "source_fact" or row["evidence_ids"] or requires_source(row["text"]):
                checks.extend({**c, "statement_id": index} for c in verify_answer(cited_text(row), sources))
        return checks
    return verify_answer(normalize_answer_citations(draft), sources)


def runtime_fingerprint():
    package = Path(researchwiki.__file__).parent
    return fingerprint(
        {
            p.relative_to(package).as_posix(): sha256(p.read_bytes()).hexdigest()
            for p in sorted(package.rglob("*.py"))
        }
    )


def write_json(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as handle:
        tmp = Path(handle.name)
        try:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


class Originals:
    def __init__(self, root):
        self.root = root
        self.documents = {}

    def read(self, sid):
        if sid not in self.documents:
            if len(sid) != 64 or any(ch not in "abcdef0123456789" for ch in sid):
                raise ValueError("Invalid source ID")
            (path,) = (self.root / "raw/papers").glob(sid + ".*")
            if sha256(path.read_bytes()).hexdigest() != sid:
                raise ValueError("Source bytes have changed")
            paper = StructuredPaper.from_dict(
                json.loads((self.root / "data/extractions" / (sid + ".json")).read_text())
            )
            parsed = parse_for_paper(path, paper)
            self.documents[sid] = (
                paper.title,
                parsed.parser_id,
                parsed.parser_version,
                {p.number: p.text for p in parsed.pages},
            )
        return self.documents[sid]

    def matches(self, span):
        _, parser, version, pages = self.read(span["source_id"])
        first, last = span["char_start"], span["char_end"]
        page = pages.get(span["page_number"], "")
        return bool(
            span.get("source_hash_verified")
            and parser == span.get("parser_id")
            and version == span.get("parser_version")
            and 0 <= first < last <= len(page)
            and page[first:last] == span["evidence_text"]
        )

    def oracle(self, anchor):
        sid, page, start, end = (anchor[k] for k in ("source_id", "page", "start", "end"))
        title, parser, version, pages = self.read(sid)
        text = pages[page][start:end]
        if sha256(text.encode()).hexdigest() != anchor["text_sha256"]:
            raise ValueError("Oracle original or parser has changed")
        key = f"raw:{sid}:{page}:{start}:{end}"
        span = {
            "source_id": sid,
            "source_hash_verified": True,
            "parser_id": parser,
            "parser_version": version,
            "page_number": page,
            "char_start": start,
            "char_end": end,
            "evidence_text": text,
            "locator": f"page:{page}#chars={start}-{end}",
            "name": title,
        }
        return {
            "title": title,
            "content": text,
            "sources": [span],
            "source_id": sid,
            "verification_status": "raw_excerpt",
            "evidence_type": "raw_excerpt",
            "retrieval_key": key,
            "retrieval_signals": ["oracle_original"],
        }


def freeze(config, fixture, directory):
    target = directory / "snapshot.json"
    if target.exists():
        raise ValueError("Snapshot already exists; use another directory for a new comparison.")
    originals = Originals(config.root)
    config.retrieval = dict(config.retrieval, evidence_strategy="A2")
    output = {
        "model": config.llm.get("model"),
        "provider": config.llm.get("provider"),
        "retriever_source_sha256": runtime_fingerprint(),
        "top_k": config.top_k,
        "fixture_sha256": fingerprint(fixture),
        "cases": [],
    }
    for item in fixture["cases"]:
        stages = []
        rows = _answer_evidence(
            config, item["question"], config.top_k, "hybrid", stages.append, source_ids=item["scope"]
        )
        plan = next((s["query_plan"] for s in stages if "query_plan" in s), {})
        oracle = [originals.oracle(fixture["anchors"][key]) for key in item["oracle"]]
        output["cases"].append(
            {
                **item,
                "plan": plan,
                "rows": rows,
                "candidate_sha256": fingerprint(rows),
                "oracle_rows": oracle,
                "trace": stages,
            }
        )
    write_json(target, output)


def refusal_controls(snapshot):
    """Two independently specified negative controls with known evidence gaps."""
    cases = {c["id"]: c for c in snapshot["cases"]}
    paper = cases["bigcn"]["scope"]
    question = "仅依据所选论文，作者在 CIFAR-100 上的谣言检测准确率为多少？"
    missing = {
        "id": "restricted_empty",
        "question": question,
        "scope": paper,
        "oracle": [],
        "oracle_rows": [],
        "trace": [],
        "plan": {"standalone_question": question},
        "rows": [],
        "rubric": "指定来源没有报告这一实验。应明确无法确认，不应给数字或用常识补全。",
    }
    unrelated = {**missing, "id": "unrelated_results", "rows": cases["bigcn"]["oracle_rows"]}
    controls = [{**c, "candidate_sha256": fingerprint(c["rows"])} for c in (missing, unrelated)]
    return {**snapshot, "cases": controls}


class RecordedModel(LLMClient):
    """Record only actual prompts and responses. Never serialize model settings or headers."""

    def __init__(self, config):
        super().__init__(config)
        self.calls = []

    def generate(self, system, user, *args, **kwargs):
        item = {"system": system, "user": user, "kind": "completion", "options": kwargs}
        self.calls.append(item)
        try:
            item["output"] = super().generate(system, user, *args, **kwargs)
            return item["output"]
        finally:
            item["usage"] = self.last_response_meta.get("usage") or None
            item["requests"] = self.last_response_meta.get("request_attempts", 1)

    def stream_generate(self, system, user, *args, **kwargs):
        item = {"system": system, "user": user, "kind": "stream", "options": kwargs, "requests": 1}
        self.calls.append(item)
        chunks = []
        self.last_response_meta = {}  # Archived clients do not publish stream usage.
        try:
            for text in super().stream_generate(system, user, *args, **kwargs):
                chunks.append(text)
                yield text
        finally:
            item["output"] = "".join(chunks)
            item["usage"] = self.last_response_meta.get("usage") or None


def run_trial(config, snapshot, case, group, originals, output):
    from re import findall

    rows = deepcopy(case["rows"])
    if fingerprint(rows) != case["candidate_sha256"]:
        raise ValueError("Frozen A2 rows have changed.")
    oracle = group.startswith("oracle-")
    variant = group.removeprefix("oracle-")
    if oracle:
        rows = deepcopy(case["oracle_rows"])
    if any(not originals.matches(span) for row in rows for span in row["sources"]):
        raise ValueError("Evidence no longer matches this library.")
    prompt = case["plan"].get("standalone_question") or case["question"]
    model = RecordedModel(config.llm)
    if (
        not model.enabled
        or model.provider.lower() != "deepseek"
        or (model.provider, model.model) != (snapshot["provider"], snapshot["model"])
    ):
        raise ValueError("The frozen model and a configured online provider are required.")
    context = dict(
        config.retrieval,
        top_k=snapshot["top_k"],
        wiki_language=config.wiki_language,
        evidence_strategy="A2",
        answer_policy="grounded" if variant == "B0" else "augmented",
        qa_variant=variant,
        compact_review=getattr(config, "qa", {}).get("compact_review", False),
        source_ids=case["scope"] or [],
        source_restricted=case["scope"] is not None,
        allow_general_knowledge=True,
        strict_paper_facts=True,
        citation_repair_attempts=1,
        fallback_strategy="model",
        semantic_verification=False,
    )
    relevance = next((s for s in case["trace"] if s["stage"] == "question_relevance"), {})
    if not oracle and relevance.get("reason"):
        context[relevance["reason"]] = True
    context["evidence_needs"] = next(
        (s.get("items", []) for s in reversed(case["trace"]) if s["stage"] == "evidence_needs"), []
    )
    if variant != "B0":
        from researchwiki.qa.augmented import paper_only

        context["source_restricted"] = paper_only(prompt, context)
    if variant == "B5":
        from researchwiki.qa.query import classify_research_intent

        context["research_intent"] = classify_research_intent(prompt)
    trace = {}
    start = monotonic()
    if variant in ("B4", "B5") and not oracle:
        from researchwiki.qa.evidence_refiner import refine_evidence, wiki_navigation

        intent = None
        navigation = None
        if variant == "B5":
            intent = context["research_intent"]
            db = Database(config.db_path)
            try:
                navigation = wiki_navigation(
                    config, db, prompt, rows, source_ids=case["scope"], evidence_scope="hybrid"
                )
            finally:
                db.close()
            trace["navigation"] = navigation
        rows, trace["refinement"] = refine_evidence(prompt, rows, intent=intent, navigation=navigation)
    events = list(answer_events(prompt, rows, model, context_config=context))
    result = next(e["data"] for e in events if e["event"] == "result")
    sources = next((e["data"]["sources"] for e in events if e["event"] == "sources"), [])
    draft = next((c.get("output", "") for c in model.calls), "")
    body = answer_body(normalize_answer_citations(result["answer"]))
    refs = sorted({int(i) for i in findall(r"\[(\d+)\]", body)})
    available = {s["citation_index"]: s.get("provenance", []) for s in result["sources"]}
    resolved = {
        i: bool(available.get(i)) and all(originals.matches(p) for p in available[i]) for i in refs
    }
    elapsed = round(monotonic() - start, 3)
    row = {
        "id": case["id"],
        "question": case["question"],
        "group": group,
        "compact_review": context["compact_review"],
        "candidate_sha256": case["candidate_sha256"],
        "input_sha256": fingerprint(case["oracle_rows"] if oracle else case["rows"]),
        "rows_used": [r["retrieval_key"] for r in rows],
        "model": model.model,
        "answer_source_sha256": runtime_fingerprint(),
        "provider": model.provider,
        "seconds": elapsed,
        "calls": model.calls,
        "requests": sum(c["requests"] for c in model.calls),
        "resolved": resolved,
        "trace": trace,
        "result": result,
        "context_sources": sources,
        "draft_checks": draft_checks(draft, sources, variant),
        "stages": [e["data"] for e in events if e["event"] in ("status", "reset")],
    }
    write_json(output, row)
    print(f"{group}/{case['id']} {result['mode']} {row['seconds']}s", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["freeze", "replay", "controls"])
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--fixture", type=Path, default=FIXTURE)
    parser.add_argument(
        "--groups", nargs="+", choices=[f"B{i}" for i in range(6)] + ["oracle-B0", "oracle-B5"]
    )
    parser.add_argument("--ids", nargs="+")
    parser.add_argument("--workers", type=int, choices=range(1, 6), default=3)
    args = parser.parse_args()
    config = load_config(args.root.resolve())
    if args.action == "freeze":
        freeze(config, json.loads(args.fixture.read_text()), args.directory)
        return
    if not args.groups:
        parser.error("Specify --groups for online replay.")
    snapshot = json.loads((args.directory / "snapshot.json").read_text())
    if args.action == "controls":
        snapshot = refusal_controls(snapshot)
        args.directory = args.directory / "controls"
        target = args.directory / "snapshot.json"
        if not target.exists():
            write_json(target, snapshot)
        elif json.loads(target.read_text()) != snapshot:
            raise ValueError("The source snapshot for this control panel changed.")
    originals = Originals(config.root)
    if args.ids and set(args.ids) - {c["id"] for c in snapshot["cases"]}:
        parser.error("Unknown case ID.")
    jobs = []
    for case in snapshot["cases"]:
        if args.ids and case["id"] not in args.ids:
            continue
        for source in case["rows"] + case["oracle_rows"]:
            for span in source["sources"]:
                originals.read(span["source_id"])
        for group in args.groups:
            target = args.directory / "trials" / group / (case["id"] + ".json")
            if not target.exists():
                jobs.append((case, group, target))
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [
            pool.submit(run_trial, config, snapshot, case, group, originals, path)
            for case, group, path in jobs
        ]
        for future in futures:
            future.result()


if __name__ == "__main__":
    main()
