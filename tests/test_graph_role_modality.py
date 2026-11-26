"""Literal support of a quotation does not make a negated experiment positive."""
import hashlib

import pytest

from researchwiki.app import ingest
from researchwiki.config import load_config
from researchwiki.graph.research import _dataset_role, project_research_graph
from researchwiki.index.database import Database
from researchwiki.verification import ClaimsService


@pytest.mark.parametrize("text", [
    "We did not test on DemoSet.",
    "We never evaluated on DemoSet.",
    "We did not\ntest on DemoSet.",
    "We plan\nto test on DemoSet.",
    "We did not train on DemoSet and test on SetB.",
    "We plan to test on DemoSet.",
    "We failed to test on DemoSet.",
    "We attempted to test on DemoSet.",
    "We will evaluate on DemoSet.",
    "If we test on DemoSet, the comparison would be informative.",
    "Can we test on DemoSet?",
    "本文未使用 DemoSet 进行测试。",
    "我们尚未在 DemoSet 上训练。",
    "我们无法在 DemoSet 上测试。",
    "我们计划使用 DemoSet 进行测试。",
    "我们将在 DemoSet 上验证。",
    "如果在 DemoSet 上测试，结果可能更好。",
])
def test_non_assertive_use_is_not_an_experimental_relation(text):
    assert _dataset_role(text, "DemoSet") == ""


def test_negation_propagates_through_conjunction_but_not_explicit_contrast():
    assert not _dataset_role("We did not train on SetA and test on SetB.", "SetB")
    assert not _dataset_role("We did not train on SetA, but tested on SetB.", "SetA")
    assert _dataset_role("We did not train on SetA, but tested on SetB.", "SetB") == "TESTED_ON"
    assert _dataset_role("We never tested on SetA. We tested on SetB.", "SetB") == "TESTED_ON"
    assert _dataset_role("我们没有在 SetA 上训练，但是使用 SetB 进行测试。", "SetB") == "TESTED_ON"


@pytest.mark.parametrize("text,name,role", [
    ("We trained on SetA and tested on SetB.", "SetA", "TRAINED_ON"),
    ("We trained on SetA and tested on SetB.", "SetB", "TESTED_ON"),
    ("We tested on\nDemoSet.", "DemoSet", "TESTED_ON"),
    ("DemoSet was used for validation.", "DemoSet", "VALIDATED_ON"),
    ("The method uses DemoSet for testing.", "DemoSet", "TESTED_ON"),
    ("本文使用 DemoSet 进行测试。", "DemoSet", "TESTED_ON"),
    ("不确定性模型在 DemoSet 上测试。", "DemoSet", "TESTED_ON"),
])
def test_affirmative_roles_preserve_entity_specific_matching(text, name, role):
    assert _dataset_role(text, name) == role
    assert not _dataset_role(text, "AnUnmentionedSet")


@pytest.mark.parametrize("statement,role", [
    ("We did not test on DemoSet.", "MENTIONS_DATASET"),
    ("We never evaluated on DemoSet.", "MENTIONS_DATASET"),
    ("We plan to test on DemoSet.", "MENTIONS_DATASET"),
    ("本文未使用 DemoSet 进行测试。", "MENTIONS_DATASET"),
    ("We tested on DemoSet.", "TESTED_ON"),
])
def test_supported_quote_does_not_promote_negated_or_planned_graph_use(tmp_path, statement, role):
    class FixtureModel:
        enabled = True

        def structured(self, *_args, **_kwargs):
            return {
                "title": "A Controlled Experiment Study",
                "datasets": [{"name": "DemoSet", "usage_status": "testing"}],
                "claims": [{"statement": statement, "claim_type": "experiment_result",
                            "entities": [{"type": "dataset", "name": "DemoSet"}],
                            "evidence": {"quote": statement}}],
            }

    config = load_config(tmp_path)
    path = tmp_path / "experiment.txt"
    path.write_text("A Controlled Experiment Study\n\n" + statement, encoding="utf-8")
    result = ingest(config, path, quality_mode="standard", llm_client=FixtureModel())
    assert result["status"] == "indexed"
    source_id = hashlib.sha256(path.read_bytes()).hexdigest()
    claims = ClaimsService(config).load(source_id)["claims"]
    assert claims and claims[0]["verification"]["status"] == "supported"
    database = Database(config.db_path)
    try:
        graph = project_research_graph(database, config.root, center="__all__")
    finally:
        database.close()
    dataset_ids = {node["id"] for node in graph["nodes"] if node["original_name"] == "DemoSet"}
    edges = [edge for edge in graph["edges"] if edge["target"] in dataset_ids]
    assert len(edges) == 1 and edges[0]["semantic"] == role
    if role == "MENTIONS_DATASET":
        assert edges[0]["verification_status"] == "pending_review"
        assert edges[0]["trust_level"] == "extracted"
        assert edges[0]["claim_ids"] == []
        assert edges[0]["evidence_refs"] == []
    else:
        assert edges[0]["verification_status"] == "supported"
        assert edges[0]["trust_level"] == "verified"
        assert edges[0]["evidence"] == statement


def test_dataset_use_excludes_external_attribution_and_distinct_variants():
    assert not _dataset_role("Prior work trained on DemoSet.", "DemoSet")
    assert not _dataset_role("Smith et al. (2020) tested on DemoSet.", "DemoSet")
    assert not _dataset_role("The method trained on DemoSet-v2.", "DemoSet")
    assert _dataset_role("The method trained on DemoSet-v2.", "DemoSet-v2") == "TRAINED_ON"
