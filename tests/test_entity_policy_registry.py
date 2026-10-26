"""Persistent identity governance is explicit, scoped and fail-closed."""
import copy
import json

import pytest

from researchwiki.wiki.entities import (
    EntityRegistry, canonical_entity, empty_entity_policy, entity_id, entity_match_key,
    load_entity_registry, registry_from_policy, validate_entity_policy,
)


def policy_group(kind, name, aliases=(), identity=None):
    return {"type": kind, "name": name, "canonical_id": identity or entity_id(kind, name),
            "aliases": list(aliases)}


def save_policy(root, policy):
    path = root / "data" / "entity_governance.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(policy, ensure_ascii=False), encoding="utf-8")


@pytest.mark.parametrize("left,right", [
    ("ＧＣＧ", "GCG"), ("G\u200bCG", "GCG"),
    ("ＰＡＩＲ（attack）", "PAIR (attack)"),
    ("GCG—Attack", "gcg attack"), ("ＡＢＣ　Dataset", "abc dataset"),
])
def test_matching_typography_is_not_semantic_inference(left, right):
    assert entity_match_key(left) == entity_match_key(right)
    registry = EntityRegistry()
    assert registry.resolve("method", left)["canonical_id"] == registry.resolve("method", right)["canonical_id"]


@pytest.mark.parametrize("left,right", [
    ("LoRA", "LoRA++"), ("C", "C#"), ("C", "C++"),
    ("Benchmark v1", "Benchmark v2"), ("Benchmark v1.1", "Benchmark v1-1"),
    ("Benchmark v1.1", "Benchmark v11"),
    ("GCG", "GCG attack"), ("jailbreak attack", "jailbreak attacks"),
])
def test_variants_remain_distinct_without_human_alias_decision(left, right):
    registry = EntityRegistry()
    assert entity_match_key(left) != entity_match_key(right)
    assert registry.resolve("method", left)["canonical_id"] != registry.resolve("method", right)["canonical_id"]


def test_unseen_fullwidth_name_has_same_identity_in_either_resolution_order():
    left, right = EntityRegistry(), EntityRegistry()
    assert left.resolve("method", "ＧＣＧ")["canonical_id"] == right.resolve("method", "GCG")["canonical_id"]


def test_source_verifier_keeps_legacy_identity_separate_from_view_normalization():
    legacy = canonical_entity("method", "ＧＣＧ")
    assert legacy["canonical_id"] == entity_id("method", "ＧＣＧ")
    assert legacy["canonical_id"] != EntityRegistry().resolve("method", "ＧＣＧ")["canonical_id"]
    assert canonical_entity("method", "ＬｏＲＡ")["name"] == "ＬｏＲＡ"
    assert canonical_entity("method", "Low-Rank Adaptation (LoRA)")["name"] == "LoRA"


def test_persisted_chosen_identity_survives_display_name_and_alias_changes(tmp_path):
    identity = entity_id("method", "GCG")
    policy = empty_entity_policy()
    policy["groups"] = [policy_group("method", "GCG attack", ["GCG", "Greedy Coordinate Gradient"], identity)]
    save_policy(tmp_path, policy)
    registry = load_entity_registry(tmp_path)
    for name in ("GCG", "GCG attack", "Greedy Coordinate Gradient"):
        assert registry.resolve("method", name)["canonical_id"] == identity
    assert registry.resolve("topic", "GCG")["canonical_id"] != identity


def test_model_supplied_id_is_not_authoritative():
    record = policy_group("method", "A Brand New Technique", identity=entity_id("method", "GCG"))
    registry = EntityRegistry([record])
    assert registry.resolve("method", record["name"])["canonical_id"] == entity_id("method", record["name"])


def test_persistent_default_extension_keeps_authoritative_chinese_label():
    policy = empty_entity_policy()
    policy["groups"] = [policy_group("method", "LoRA", ["One More LoRA Alias"])]
    result = registry_from_policy(policy).resolve("method", "One More LoRA Alias")
    assert result["name_zh"] == "低秩适配"
    assert result["canonical_id"] == entity_id("method", "LoRA")


def test_policy_redirect_chain_resolves_to_chosen_identity():
    policy = empty_entity_policy()
    first = policy_group("method", "GCG")
    second = policy_group("method", "GCG attack")
    third = policy_group("method", "Greedy Coordinate Gradient", ["GCG", "GCG attack"])
    policy["groups"] = [third]
    policy["redirects"] = [
        {"type": "method", "from_id": first["canonical_id"], "to_id": second["canonical_id"]},
        {"type": "method", "from_id": second["canonical_id"], "to_id": third["canonical_id"]},
    ]
    registry = registry_from_policy(policy)
    assert registry.resolve_id(first["canonical_id"]) == third["canonical_id"]
    assert registry.resolve("method", "GCG")["canonical_id"] == third["canonical_id"]


@pytest.mark.parametrize("mutation", ["cycle", "cross_type", "unknown_target", "conflict", "default_conflict", "unsafe_path"])
def test_invalid_policy_cannot_silently_select_a_canonical_entity(mutation):
    policy = empty_entity_policy()
    first, second = policy_group("method", "GCG"), policy_group("method", "GCG attack")
    policy["groups"] = [first, second]
    if mutation == "cycle":
        policy["redirects"] = [{"type": "method", "from_id": first["canonical_id"], "to_id": second["canonical_id"]},
                               {"type": "method", "from_id": second["canonical_id"], "to_id": first["canonical_id"]}]
    elif mutation == "cross_type":
        policy["redirects"] = [{"type": "method", "from_id": first["canonical_id"], "to_id": entity_id("dataset", "GCG")}]
    elif mutation == "unknown_target":
        policy["redirects"] = [{"type": "method", "from_id": first["canonical_id"], "to_id": entity_id("method", "Unknown") }]
    elif mutation == "conflict":
        second["aliases"] = ["ＧＣＧ"]
    elif mutation == "default_conflict":
        first["aliases"] = ["Low-Rank Adaptation (LoRA)"]
    elif mutation == "unsafe_path":
        policy["redirects"] = [{"type": "method", "from_id": first["canonical_id"], "to_id": second["canonical_id"],
                                "from_path": "../secret.md"}]
    with pytest.raises(ValueError):
        validate_entity_policy(policy)


def test_audit_revision_and_candidate_decisions_do_not_invalidate_projection():
    policy = empty_entity_policy()
    policy["groups"] = [policy_group("method", "GCG", ["GCG attack"])]
    modified = copy.deepcopy(policy)
    modified.update(revision=9, history=[{"time": "today"}], decisions={"candidate": "dismissed"})
    assert registry_from_policy(policy).policy_fingerprint == registry_from_policy(modified).policy_fingerprint
    modified["groups"][0]["aliases"].append("Explicit GCG Alias")
    assert registry_from_policy(policy).policy_fingerprint != registry_from_policy(modified).policy_fingerprint


def test_invalid_json_fails_closed_without_rewriting_policy(tmp_path):
    path = tmp_path / "data" / "entity_governance.json"
    path.parent.mkdir()
    path.write_text("{invalid json", encoding="utf-8")
    with pytest.raises(ValueError, match="无法读取"):
        load_entity_registry(tmp_path)
    assert path.read_text() == "{invalid json"


def test_manifest_anchor_preserves_historical_fullwidth_identity(tmp_path):
    identity = entity_id("method", "ＧＣＧ")
    manifest = {"compiler": "researchwiki.compiler.v2", "pages": [{"id": identity}],
                "entities": [policy_group("method", "ＧＣＧ")]}
    (tmp_path / "wiki").mkdir()
    (tmp_path / "wiki" / "manifest.json").write_text(json.dumps(manifest))
    registry = load_entity_registry(tmp_path)
    assert registry.resolve("method", "GCG")["canonical_id"] == identity


def test_ambiguous_existing_typography_is_not_implicitly_merged(tmp_path):
    wide, plain = policy_group("method", "ＧＣＧ"), policy_group("method", "GCG")
    manifest = {"compiler": "researchwiki.compiler.v2", "pages": [{"id": wide["canonical_id"]}, {"id": plain["canonical_id"]}],
                "entities": [wide, plain]}
    (tmp_path / "wiki").mkdir()
    (tmp_path / "wiki" / "manifest.json").write_text(json.dumps(manifest))
    registry = load_entity_registry(tmp_path)
    assert registry.resolve("method", "ＧＣＧ")["canonical_id"] == wide["canonical_id"]
    assert registry.resolve("method", "GCG")["canonical_id"] == plain["canonical_id"]
    with pytest.raises(ValueError, match="多个已登记实体"):
        registry.resolve("method", "gCg")
    policy = empty_entity_policy()
    policy["groups"] = [wide, plain]
    validate_entity_policy(policy)


def test_untrusted_and_inactive_manifest_id_cannot_override_identity(tmp_path):
    fake = policy_group("method", "New Name", identity=entity_id("method", "Other Name"))
    manifest = {"compiler": "researchwiki.compiler.v2", "pages": [], "entities": [fake]}
    (tmp_path / "wiki").mkdir()
    path = tmp_path / "wiki" / "manifest.json"
    path.write_text(json.dumps(manifest))
    assert load_entity_registry(tmp_path).resolve("method", "New Name")["canonical_id"] != fake["canonical_id"]
    manifest["pages"] = [{"id": fake["canonical_id"]}]
    path.write_text(json.dumps(manifest))
    assert load_entity_registry(tmp_path).resolve("method", "New Name")["canonical_id"] != fake["canonical_id"]
