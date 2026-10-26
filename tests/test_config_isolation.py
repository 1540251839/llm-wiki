from copy import deepcopy

from researchwiki.config import DEFAULT_CONFIG, load_config


def test_workspaces_do_not_share_mutable_nested_defaults(tmp_path):
    before = deepcopy(DEFAULT_CONFIG)
    first = load_config(tmp_path / "first")
    first.wiki["root"] = "./knowledge"
    first.retrieval["vector"]["enabled"] = True
    first.ingestion["quality_mode"] = "high"
    second = load_config(tmp_path / "second")
    assert DEFAULT_CONFIG == before
    assert second.wiki == before["wiki"]
    assert second.retrieval == before["retrieval"]
    assert second.ingestion == before["ingestion"]
