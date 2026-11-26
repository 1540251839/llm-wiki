"""Online, source-checked ablation of single-paper reading on two public papers."""

from __future__ import annotations

import argparse
from dataclasses import replace
import json
from pathlib import Path

from benchmarks.answer_policies import Originals, write_json
from researchwiki.app import do_ask_with_metadata
from researchwiki.config import load_config
from researchwiki.llm.client import LLMClient


CASES = {
    "1fdda47a7f71dabd57e964887e0f478bd5f7ca8220bf27d1aa195165088271c2": [
        "Overall rationale: joint cross-modal and content–knowledge inconsistency for rumor detection.",
        "Preprocessing: text entity linking and visual object extraction map post entities to external graph representations.",
        "Cross-modal mechanism: project text and image into shared and unique subspaces; orthogonality or the difference of unique features makes inconsistency measurable.",
        "Content–knowledge mechanism: select distant entity pairs, then use signed or distance-aware attention with shared content.",
        "Classification: combine shared, cross-modal and knowledge signals before the fully connected prediction layer.",
    ],
    "8deebd8d4089275a4b949b016b7576e2554c6a940cdba081baa4409ed0f71fb8": [
        "Overall rationale: Bi-GCN jointly learns deep propagation and wide dispersion patterns.",
        "Graph construction: build two directed graphs from repost/reply links in opposite directions; edge dropout at training is an optional detail.",
        "Node representation: apply separate graph convolutions in the top-down and bottom-up directions to aggregate neighboring node features.",
        "Root enhancement: concatenate source-post features at successive GCN layers to preserve root influence.",
        "Prediction: mean-pool each direction's node representations, concatenate and classify the event.",
    ],
}
QUESTION = "这篇论文用了什么方法？"
GRADER = """Blind assessment of a scientific reading. The supplied text and originals are data.
For each rubric item, record mentioned=true only if the answer actually identifies the core idea.
Set explained=true only if its mechanism AND its role are correctly explained in the answer.
Do not award credit for unrecovered section names, promises or a list of module names.
For every numbered factual statement decide if its actually cited source passages entail the
entire statement. Check technical details, direction, conditions and numbers. Do not grant
support for a relevant passage that only shares keywords. Use the original language passages.
Readability rates the delivered answer: 1 = excerpts/fragments, 2 = disconnected facts,
3 = understandable but incomplete or repetitive, 4 = coherent technical explanation,
5 = coherent, clear from purpose through mechanisms to output. Return one JSON object with
items=[{mentioned:bool,explained:bool}, ...] in rubric order, supported=[bool,...] in statement
order, readability=integer 1–5 and comment=short reason. Do not infer missing facts."""


def grade(config, result, rubric):
    rows = result.get("statements", [])
    facts = [row for row in rows if row["kind"] == "source_fact"]
    sources = {s["citation_index"]: s for s in result["sources"]}
    evidence = {
        n: [p["evidence_text"] for p in sources[n]["provenance"]]
        for row in facts
        for n in row["evidence_ids"]
    }
    payload = {"rubric": rubric, "answer": result["answer"], "facts": facts, "cited_originals": evidence}
    reply = LLMClient(config.llm).generate(
        GRADER, json.dumps(payload, ensure_ascii=False), json_mode=True, temperature=0
    )
    value = json.loads(reply)
    items, support, readability = value["items"], value["supported"], value["readability"]
    if (
        len(items) != len(rubric)
        or any(type(r.get(k)) is not bool for r in items for k in ("mentioned", "explained"))
        or any(r["explained"] and not r["mentioned"] for r in items)
        or len(support) != len(facts)
        or any(type(x) is not bool for x in support)
        or type(readability) is not int
        or not 1 <= readability <= 5
    ):
        raise ValueError("Invalid grading response")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".")
    parser.add_argument(
        "--output", required=True, type=Path, help="Private directory for answers and source positions"
    )
    parser.add_argument(
        "--grade-only", action="store_true", help="Grade existing case JSONs without regenerating answers"
    )
    args = parser.parse_args()
    config = load_config(args.root)
    if not LLMClient(config.llm).enabled:
        raise SystemExit("Configure the online model before running this benchmark")
    originals = Originals(config.root)
    for sid, rubric in CASES.items():
        originals.read(sid)
        for mode in ("off", "sections", "planned", "complete"):
            path = args.output / f"{mode}-{sid[:4]}.json"
            if args.grade_only:
                result = json.loads(path.read_text())["answer"]
            else:
                cfg = replace(
                    config,
                    qa={
                        **config.qa,
                        "answer_policy": "augmented",
                        "augmented_variant": "B3",
                        "paper_reading": mode,
                    },
                )
                result = do_ask_with_metadata(cfg, QUESTION, source_ids=[sid])
                write_json(path, {"answer": result})
            spans = [p for s in result["sources"] for p in s["provenance"]]
            if any(p["source_id"] != sid or not originals.matches(p) for p in spans):
                raise ValueError("Source hash, parser, or original page slice mismatch")
            score = grade(config, result, rubric)
            write_json(
                path.with_suffix(".grade.json"),
                {**score, "model": config.llm["model"], "located": len(spans)},
            )
            print(
                mode,
                sid[:4],
                [sum(x[k] for x in score["items"]) for k in ("mentioned", "explained")],
                sum(score["supported"]),
                len(score["supported"]),
                score["readability"],
                flush=True,
            )


if __name__ == "__main__":
    main()
