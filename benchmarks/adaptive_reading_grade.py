"""Blindly grade saved online runs against the same published-paper rubric and cited originals."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path

from benchmarks.answer_policies import write_json
from benchmarks.paper_reading import CASES, grade
from researchwiki.config import load_config

dual, bigcn = CASES.values()
RUBRIC = {
    "overview": ["Temporal text modeling of post sequences", "Bidirectional propagation graphs",
                 "Multimodal and knowledge inconsistency", "Group approaches and ground examples in distinct papers"],
    "knowledge": [dual[1], dual[3], "Explain how content and knowledge inconsistency contribute to rumor prediction"],
    "bigcn": bigcn, "inconsistency": dual,
    "number": ["Report 89.0% accuracy for GRU-2 on Weibo within 12 hours, with the correct Ma paper. No Twitter swap."],
    "compare": ["Explain how both target methods approach rumor detection", "Compare graph inputs or signals on a shared dimension",
                "Contrast bidirectional propagation and content–knowledge inconsistency without conflating them"],
    "limitations": ["Identify at least one particular paper's documented limitation", "Explain the consequence of the limitation",
                    "Explicitly distinguish evidence-backed limitations and generalizable analysis or hypotheses"],
}
RUBRIC["raw_library"] = bigcn
RUBRIC["no_graph"] = RUBRIC["knowledge"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("groups", nargs="+", type=Path)
    parser.add_argument("--root", default=".")
    args = parser.parse_args()
    config = load_config(args.root)

    def assess(path):
        out = path.with_suffix(".grade.json")
        case = json.loads(path.read_text())
        value = grade(config, case["answer"], RUBRIC[path.stem])
        write_json(out, value)

    paths = [group / (key + ".json") for group in args.groups for key in RUBRIC]
    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(assess, paths))


if __name__ == "__main__":
    main()
