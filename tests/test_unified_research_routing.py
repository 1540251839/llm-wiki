"""The workbench exposes one mode; HTTP auto dispatch preserves specialized evidence paths."""
from pathlib import Path

import pytest

from researchwiki.research.routing import research_route


@pytest.mark.parametrize("question, options, expected", [
    ("分析这篇论文", {"source_ids": ["a"]}, ("direct", "paper_reading")),
    ("总结一下", {"source_ids": ["a"]}, ("direct", "paper_reading")),
    ("分析这篇论文", {}, ("direct", "paper_reading")),
    ("这篇论文的准确率是多少？", {"source_ids": ["a"]}, ("direct", "precise_fact")),
    ("比较这三篇论文的技术路线和局限", {"source_ids": ["a", "b", "c"]}, ("agents", "research_synthesis")),
    ("有哪些值得借鉴的研究思路？", {}, ("agents", "research_synthesis")),
    ("比较实验结果", {"experiment_ids": {"a": "row"}}, ("direct", "experiment")),
    ("分析现有技术路线", {"evidence_strategy": "A0"}, ("direct", "explicit_evidence_controls")),
])
def test_research_task_route(question, options, expected):
    assert research_route(question, **options) == expected


def test_one_workbench_entry():
    root = Path(__file__).resolve().parents[1] / "researchwiki" / "web" / "static"
    markup = (root / "index.html").read_text()
    js = (root / "app.js").read_text()
    assert "多智能体增强问答" in markup
    assert "ask-research-mode" not in markup and "ask-research-mode" not in js
    assert 'research_mode: "auto"' in js
    assert 'payload.stage === "research_route"' in js
