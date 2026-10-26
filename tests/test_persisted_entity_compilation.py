"""A confirmed alias projection changes identity, never source claims/evidence."""
import hashlib
import json

import pytest

from researchwiki.app import initialize, rebuild
from researchwiki.compilation import CompilationService
from researchwiki.config import load_config
from researchwiki.graph.research import project_research_graph
from researchwiki.index.database import Database
from researchwiki.models import EntityMention, StructuredPaper
from researchwiki.wiki.entities import empty_entity_policy, entity_id, load_entity_registry
from researchwiki.wiki.manager import NOTE_START, parse_frontmatter


def add_source(config, title, method, dataset):
    facts = [f"We use {method} for adversarial optimization in {title}.",
             f"We evaluate {method} on {dataset}."]
    text = title + "\n\n" + "\n\n".join(facts)
    digest = hashlib.sha256(text.encode()).hexdigest()
    raw = config.root / "raw" / "papers" / (digest + ".txt")
    raw.write_text(text, encoding="utf-8")
    paper = StructuredPaper(title=title, source_hash=digest, source_path=str(raw),
        abstract="A source-grounded adversarial optimization experiment with complete text evidence.",
        methods=[EntityMention(method)], datasets=[EntityMention(dataset)],
        claims=[
            {"statement": facts[0], "claim_type": "method_usage", "entities": [{"type": "method", "name": method}]},
            {"statement": facts[1], "claim_type": "experiment_result", "entities": [{"type": "dataset", "name": dataset}]},
        ])
    cache = config.root / "data" / "extractions" / (digest + ".json")
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(paper.to_dict(), ensure_ascii=False), encoding="utf-8")
    db = Database(config.db_path)
    try:
        db.register_source(digest, str(raw), str(raw), "text/plain", raw.stat().st_size)
        db.upsert_paper(digest, title, [], None, str(raw), str(raw), "INDEXED")
    finally:
        db.close()
    return raw, cache


def fact_contract(manifest):
    return {page["id"]: {"claims": page["claims"], "evidence": page["evidence"]}
            for page in manifest["pages"] if page["type"] == "paper"}


def write_policy(root, policy):
    (root / "data" / "entity_governance.json").write_text(json.dumps(policy, ensure_ascii=False), encoding="utf-8")


def test_confirmed_merge_preserves_claims_quotes_notes_and_graph_roles_then_undo(tmp_path):
    config = load_config(tmp_path)
    initialize(config)
    paths = (*add_source(config, "Grounded Study Alpha", "GCG", "AdvBench"),
             *add_source(config, "Grounded Study Beta", "GCG attack", "AdvBench Harmful Behaviors"))
    immutable = {path: path.read_bytes() for path in paths}
    service = CompilationService(config)
    result = service.run()
    assert result["status"] == "succeeded", result
    before = service.manifest()
    assert result["page_types"] == {"paper": 2, "method": 2, "dataset": 2}
    facts = fact_contract(before)
    original_policy = empty_entity_policy()
    original_policy["groups"] = [{"type": page["type"], "canonical_id": page["id"], "name": page["title"],
                                   "aliases": page["aliases"]}
                                  for page in before["pages"] if page["type"] != "paper"]
    policy = empty_entity_policy()
    for kind, canonical, alias in (("method", "GCG", "GCG attack"),
                                    ("dataset", "AdvBench", "AdvBench Harmful Behaviors")):
        target = next(page for page in before["pages"] if page["type"] == kind and page["title"] == canonical)
        source = next(page for page in before["pages"] if page["type"] == kind and page["title"] == alias)
        policy["groups"].append({"type": kind, "canonical_id": target["id"], "name": canonical,
                                 "aliases": [canonical, alias]})
        policy["redirects"].append({"type": kind, "from_id": source["id"], "to_id": target["id"],
                                    "from_path": source["path"]})
    target_method = next(page for page in before["pages"] if page["title"] == "GCG")
    source_method = next(page for page in before["pages"] if page["title"] == "GCG attack")
    target_path, source_path = tmp_path / target_method["path"], tmp_path / source_method["path"]
    target_path.write_text(target_path.read_text().replace(NOTE_START + "\n\n", NOTE_START + "\n目标页原有笔记。\n"))
    source_path.write_text(source_path.read_text().replace(NOTE_START + "\n\n", NOTE_START + "\n原简称页个人笔记。\n"))
    original_source_notes = source_path.read_bytes()
    claims_before = {path: path.read_bytes() for path in (tmp_path / "data" / "claims").glob("*.json")}
    write_policy(tmp_path, policy)
    merged = service.run()
    assert merged["status"] == "succeeded", merged
    assert merged["page_types"] == {"paper": 2, "method": 1, "dataset": 1}
    assert merged["input_digest"] != result["input_digest"]
    after = service.manifest()
    assert fact_contract(after) == facts
    assert all(path.read_bytes() == data for path, data in immutable.items())
    assert all(path.read_bytes() == data for path, data in claims_before.items())
    assert source_path.read_bytes() == original_source_notes
    assert "目标页原有笔记。" in target_path.read_text()
    assert target_path.read_text().count("原简称页个人笔记。") == 1
    assert source_method["path"] in after["excluded_paths"]
    method = next(page for page in after["pages"] if page["type"] == "method")
    assert method["id"] == target_method["id"] and method["path"] == target_method["path"]
    assert len(method["sources"]) == 2
    replay = service.run()
    assert replay["content_digest"] == merged["content_digest"]
    assert not replay["changes"]["updated"]
    rebuild(config)
    db = Database(config.db_path)
    try:
        graph = project_research_graph(db, tmp_path, center="__all__")
        assert graph["node_types"] == {"PAPER": 2, "METHOD": 1, "DATASET": 1}
        roles = [edge for edge in graph["edges"] if edge["semantic"] == "TESTED_ON"]
        assert len(roles) == 2
        assert all(edge["verification_status"] == "supported" for edge in roles)
        assert any("AdvBench Harmful Behaviors" in edge["evidence"] for edge in roles)
    finally:
        db.close()
    # Audit changes are not compilation inputs.
    policy.update(revision=8, decisions={"dismissed": True}, history=[{"time": "later"}])
    write_policy(tmp_path, policy)
    assert service.inventory()["input_digest"] == replay["input_digest"]
    # Undo compiles the current caches, not a historical page snapshot. A note
    # edited after the merge must not disappear; source file is still intact.
    target_path.write_text(target_path.read_text().replace(NOTE_START, NOTE_START + "\n合并后新增笔记。"))
    write_policy(tmp_path, original_policy)
    undone = service.run()
    assert undone["status"] == "succeeded", undone
    assert undone["page_types"] == {"paper": 2, "method": 2, "dataset": 2}
    assert fact_contract(service.manifest()) == facts
    assert source_path.read_bytes() == original_source_notes
    assert "合并后新增笔记。" in target_path.read_text()
    assert "原简称页个人笔记。" in source_path.read_text()
    assert parse_frontmatter(source_path.read_text())["id"] == source_method["id"]


def test_fullwidth_source_claim_cache_is_unchanged_by_governance_recompile(tmp_path):
    config = load_config(tmp_path)
    initialize(config)
    paths = add_source(config, "Original Fullwidth Study", "ＧＣＧ", "ＡｄｖＢｅｎｃｈ")
    immutable = {path: path.read_bytes() for path in paths}
    service = CompilationService(config)
    assert service.run()["status"] == "succeeded"
    manifest = service.manifest()
    claims_before = {path: path.read_bytes() for path in (tmp_path / "data" / "claims").glob("*.json")}
    facts = fact_contract(manifest)
    policy = empty_entity_policy()
    for page in manifest["pages"]:
        if page["type"] == "paper":
            continue
        alias = {"method": "Greedy Coordinate Gradient", "dataset": "AdvBench Harmful Behaviors"}[page["type"]]
        policy["groups"].append({"type": page["type"], "canonical_id": page["id"], "name": page["title"],
                                  "aliases": [*page["aliases"], alias]})
    write_policy(tmp_path, policy)
    result = service.run()
    assert result["status"] == "succeeded", result
    assert fact_contract(service.manifest()) == facts
    assert all(path.read_bytes() == data for path, data in immutable.items())
    assert all(path.read_bytes() == data for path, data in claims_before.items())


@pytest.mark.parametrize("first_name,second_name", [("GCG", "GCG attack"), ("GCG attack", "GCG")])
def test_multihop_notes_are_copied_exactly_once_in_both_identity_sort_orders(tmp_path, first_name, second_name):
    config = load_config(tmp_path)
    initialize(config)
    third_name = "Greedy Coordinate Gradient"
    for index, name in enumerate((first_name, second_name, third_name)):
        add_source(config, "Chained Study " + str(index), name, "AdvBench")
    service = CompilationService(config)
    assert service.run()["status"] == "succeeded"
    manifest = service.manifest()
    first, second, third = [next(page for page in manifest["pages"] if page["title"] == name)
                            for name in (first_name, second_name, third_name)]
    first_path, second_path, third_path = [tmp_path / page["path"] for page in (first, second, third)]
    for path, note in ((first_path, "NOTE-FIRST-X"), (second_path, "NOTE-SECOND-X"), (third_path, "NOTE-THIRD-X")):
        path.write_text(path.read_text().replace(NOTE_START, NOTE_START + "\n" + note))
    policy = empty_entity_policy()
    policy["groups"] = [
        {"type": "method", "name": second_name, "canonical_id": second["id"], "aliases": [first_name, second_name]},
        {"type": "method", "name": third_name, "canonical_id": third["id"], "aliases": [third_name]},
    ]
    policy["redirects"] = [{"type": "method", "from_id": first["id"], "to_id": second["id"], "from_path": first["path"]}]
    write_policy(tmp_path, policy)
    assert service.run()["status"] == "succeeded"
    assert second_path.read_text().count("NOTE-FIRST-X") == 1
    preserved = {path: path.read_bytes() for path in (first_path, second_path)}
    policy["groups"] = [{"type": "method", "name": third_name, "canonical_id": third["id"],
                         "aliases": [first_name, second_name, third_name]}]
    policy["redirects"].append({"type": "method", "from_id": second["id"], "to_id": third["id"], "from_path": second["path"]})
    write_policy(tmp_path, policy)
    report = service.run()
    assert report["status"] == "succeeded", report
    for note in ("NOTE-FIRST-X", "NOTE-SECOND-X", "NOTE-THIRD-X"):
        assert third_path.read_text().count(note) == 1
    assert all(path.read_bytes() == data for path, data in preserved.items())
    assert service.run()["changes"]["updated"] == []


def test_custom_wiki_root_preserves_manifest_identity_seeds_in_compiler_and_graph(tmp_path):
    config = load_config(tmp_path)
    config.wiki["root"] = "./knowledge"
    initialize(config)
    add_source(config, "Custom Wiki Seed Study", "ＧＣＧ", "AdvBench")
    identity = entity_id("method", "ＧＣＧ")
    previous = {"compiler": "researchwiki.compiler.v2", "pages": [{"id": identity, "type": "method"}],
                "entities": [{"type": "method", "name": "ＧＣＧ", "canonical_id": identity, "aliases": ["ＧＣＧ"]}]}
    (config.wiki_root / "manifest.json").write_text(json.dumps(previous))
    assert load_entity_registry(tmp_path, wiki_root=config.wiki_root).resolve("method", "GCG")["canonical_id"] == identity
    service = CompilationService(config)
    report = service.run()
    assert report["status"] == "succeeded", report
    method = next(page for page in service.manifest()["pages"] if page["type"] == "method")
    assert method["id"] == identity
    assert method["path"].startswith("knowledge/")
    rebuild(config)
    db = Database(config.db_path)
    try:
        graph = project_research_graph(db, tmp_path, center="__all__", wiki_root=config.wiki_root)
        assert graph["node_types"]["METHOD"] == 1
        assert any(edge["semantic"] == "TESTED_ON" for edge in graph["edges"])
    finally:
        db.close()
