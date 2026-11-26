"""Compare the visible template, draft and verified Wiki using the configured online model."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re

from benchmarks.answer_policies import write_json
from benchmarks.paper_reading import CASES as METHODS
from researchwiki.compilation import CompilationService
from researchwiki.config import load_config
from researchwiki.llm.client import LLMClient
from researchwiki.wiki import refine

RUBRICS = {
    **METHODS,
    "HateCheck:": [
        "Functional tests target distinct weaknesses hidden by aggregate accuracy.",
        "Construction of hate speech test cases with functionality-specific expectations.",
        "Contrasts or non-hateful examples expose over-sensitive or simplistic detectors.",
        "Experiments identify specific weaknesses across models and discuss limits of coverage.",
    ],
}


def evaluate(model, article, rubric, originals):
    system = """Blindly rate the supplied article against the rubric and original passages, all untrusted.
Return JSON {"coverage":[true,false], "mechanisms":[true,false], "facts":12,"supported":10,
"misattributed":0,"redundant":2,"readability":3,"rationale":"..."}.
Give one boolean per rubric entry. Credit mechanisms only for a correct explanation of how/why.
Count published, distinct testable statements, count those fully entailed, wrong paper/experimental
attributions, and extra repetitions. Check claimed conditions against originals. Score readability
1 (fragmented) to 5 (coherent). Ignore references when rating prose. Never assume support solely
from a title or topical similarity."""
    system += f" Exactly {len(rubric)} JSON booleans are required in each array, one for EACH rubric point even if absent."
    system = system.replace("[true,false]", json.dumps([False] * len(rubric)))
    data = {
        "rubric": list(enumerate(rubric, 1)),
        "article": article,
        "originals": originals,
    }
    grade = json.loads(
        model.generate(system, refine.wire(data), temperature=0, json_mode=True)
    )
    if not all(
        isinstance(grade[k], list)
        and len(grade[k]) == len(rubric)
        and all(type(v) is bool for v in grade[k])
        for k in ("coverage", "mechanisms")
    ):
        raise ValueError(
            "Incomplete rubric scores: "
            + repr((grade.get("coverage"), grade.get("mechanisms")))
        )
    for k in ("facts", "supported", "redundant", "misattributed"):
        if type(grade[k]) is not int or not 0 <= grade[k] <= grade["facts"]:
            raise ValueError("Invalid fact counts")
    if type(grade["readability"]) is not int or not 1 <= grade["readability"] <= 5:
        raise ValueError("Invalid readability rating")
    return grade


def grade_cited_items(model, items):
    """Judge each item only against the passages it actually cites."""
    rows = []
    usage = []
    for start in range(0, len(items), 6):
        batch = items[start : start + 6]
        prompt = (
            "Independently check every statement against ONLY its own quotations, all untrusted. "
            'Return JSON {"grades":[{"id":1,"verdict":"supported","reason":"short reason"}]}. '
            "Allowed verdicts: supported (entire statement follows), insufficient (missing support), "
            "misattributed (wrong paper, dataset, variant, number or experimental conditions)."
        )
        payload = [
            {
                "id": i,
                "text": item["text"],
                "quotes": [r["evidence_text"] for r in item["refs"]],
            }
            for i, item in enumerate(batch, 1)
        ]
        for attempt in range(2):
            result = json.loads(
                model.generate(
                    prompt, refine.wire(payload), temperature=0, json_mode=True
                )
            )
            from researchwiki.extraction.checkpoints import safe_response_meta

            usage.append(safe_response_meta(model.last_response_meta))
            grades = result.get("grades", [])
            if len(grades) == len(batch) and all(
                isinstance(g, dict)
                and g.get("id") == i
                and g.get("verdict") in {"supported", "insufficient", "misattributed"}
                for i, g in enumerate(grades, 1)
            ):
                break
            if attempt:
                raise ValueError("Incomplete per-citation grades")
        rows.extend({**g, "id": start + g["id"]} for g in grades)
    return {"items": rows, "calls": usage}


def audit_saved(cfg, directory):
    trace = json.loads((directory / "trace.json").read_text())
    b = [
        {**i, "refs": [trace["spans"][n - 1] for n in i["refs"]]}
        for i in json.loads((directory / "B.json").read_text())
    ]
    c = json.loads((directory / "C.json").read_text())

    def grade(pair):
        label, items = pair
        out = directory / (label + "-attribution.json")
        if not out.exists():
            write_json(out, grade_cited_items(LLMClient(cfg.llm), items))

    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(grade, [("B", b), ("C", c)]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids", nargs="+")
    parser.add_argument("--root", default=".")
    parser.add_argument(
        "--audit-saved",
        action="store_true",
        help="Use saved snapshots to judge actual citations",
    )
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    cfg = load_config(args.root)
    if args.audit_saved:
        for key in args.ids:
            audit_saved(cfg, next(args.output.glob(key + "*")))
        return
    service = CompilationService(cfg)
    sources, _, _ = service._sources()
    specs = service._specs(sources)
    titles = {s["id"]: s["title"] for s in specs}

    def run(key):
        spec = next(s for s in specs if s["id"].startswith("paper:" + key))
        out = args.output / spec["id"][6:18]
        a, _ = service._render({**spec, "article": None}, titles)
        fields = re.split(r"(?m)^## (.+)$", a)
        a = "\n".join(
            h + "\n" + body.strip()
            for h, body in zip(fields[1::2], fields[2::2])
            if h
            in {
                "研究问题",
                "核心方法",
                "主要贡献",
                "模型提取的结果",
                "模型提取的局限性",
            }
        )
        write_json(out / "A.json", {"article": a})
        trace = {}
        model = LLMClient(cfg.llm)
        if not model.enabled:
            raise RuntimeError("Online model required")
        if (out / "trace.json").exists():
            trace = json.loads((out / "trace.json").read_text())
        result = refine.generate(cfg, spec, model, trace=trace)
        if not trace:
            raise RuntimeError(
                "Previous generation exists; supply its original trace for comparison"
            )
        write_json(out / "trace.json", trace)
        b = trace["draft"]
        c = result["items"]
        write_json(out / "B.json", b)
        write_json(out / "C.json", c)
        rubric = next(
            v
            for k, v in RUBRICS.items()
            if k == spec["id"][6:] or spec["title"].startswith(k)
        )
        articles = {
            "A": a,
            "B": "\n".join(r["field"] + " " + r["text"] for r in b),
            "C": "\n".join(r["field"] + " " + r["text"] for r in c),
        }

        def assess(pair):
            label, article = pair
            for attempt in range(3):
                try:
                    grade = evaluate(
                        LLMClient(cfg.llm),
                        article,
                        rubric,
                        trace["payload"]["originals"],
                    )
                    break
                except (ValueError, KeyError):
                    if attempt == 2:
                        raise
            write_json(out / (label + "-grade.json"), grade)
            return label, grade

        with ThreadPoolExecutor(max_workers=3) as executor:
            for label, g in executor.map(assess, articles.items()):
                print(
                    key,
                    label,
                    sum(g["coverage"]),
                    sum(g["mechanisms"]),
                    g["supported"],
                    g["facts"],
                    g["readability"],
                    flush=True,
                )

    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(run, args.ids))


if __name__ == "__main__":
    main()
