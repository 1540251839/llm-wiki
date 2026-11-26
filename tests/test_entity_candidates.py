import hashlib
import json
from copy import deepcopy
from unittest.mock import patch

import pytest

from researchwiki.verification.claims import VERIFIER_VERSION
from researchwiki.config import Config, DEFAULT_CONFIG
from researchwiki.index.database import Database
from researchwiki.wiki.entities import entity_id
from researchwiki.wiki.entity_candidates import (
    candidates, entity_evidence, entity_inventory, formatting_key,
    find_candidate, hard_variant_conflict, pair_candidate, pair_fingerprint, pair_key,
)
from researchwiki.wiki.manager import replace_frontmatter


@pytest.fixture
def library(tmp_path):
    values = deepcopy(DEFAULT_CONFIG)
    config = Config(root=tmp_path, **values)
    db = Database(config.db_path)
    manifest = {"schema_version": 3, "pages": [], "excluded_paths": []}

    def save():
        (config.wiki_root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    def source(text):
        sid = hashlib.sha256(text.encode()).hexdigest()
        raw = tmp_path / "raw" / "papers" / (sid + ".txt")
        raw.parent.mkdir(parents=True, exist_ok=True)
        raw.write_text(text, encoding="utf-8")
        db.register_source(sid, str(raw), str(raw), "text/plain", raw.stat().st_size)
        db.upsert_paper(sid, "A Grounded Study", [], 2024, str(raw), str(raw), "INDEXED")
        return sid, raw

    def add(name, kind="method", *, aliases=None, source_ids=None, claims=None, display=""):
        cid = entity_id(kind, name)
        directory = config.wiki_root / (kind + "s")
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / (str(len(manifest["pages"])) + ".md")
        front = {"id": cid, "canonical_id": cid, "type": kind, "title": name,
                 "display_title": display or name, "aliases": aliases or [name], "sources": source_ids or []}
        path.write_text(replace_frontmatter("# " + name + "\n\nA generated entity page.", front), encoding="utf-8")
        pk = db.conn.execute("INSERT INTO wiki_pages(title,type,path) VALUES(?,?,?)", (name, kind, str(path))).lastrowid
        db.conn.commit()
        page = {"id": cid, "type": kind, "title": name, "display_title": display or name,
                "aliases": aliases or [name], "sources": source_ids or [],
                "path": path.relative_to(tmp_path).as_posix(), "claims": claims or []}
        manifest["pages"].append(page)
        save()
        return cid, path, pk, page

    yield config, db, manifest, add, source, save
    db.close()


def names(value):
    return {frozenset((item["left"]["name"], item["right"]["name"])) for item in value["items"]}


def test_known_discovery_candidates_do_not_merge_or_write(library):
    config, db, manifest, add, source, _ = library
    sid, raw = source("GCG attack uses Greedy Coordinate Gradient.\n\nAdvBench Harmful Behaviors is an evaluation set.")
    for name, kind in [("GCG", "method"), ("GCG attack", "method"),
                       ("jailbreak attack", "topic"), ("jailbreak attacks", "topic"),
                       ("LLM jailbreak attack", "topic"), ("AdvBench behavior dataset", "dataset"),
                       ("AdvBench Harmful Behaviors", "dataset")]:
        add(name, kind, source_ids=[sid])
    immutable = {path: path.read_bytes() for path in config.wiki_root.rglob("*") if path.is_file()}
    result = candidates(config, {"schema_version": 1, "decisions": {}})
    pairs = names(result)
    assert frozenset(("GCG", "GCG attack")) in pairs
    assert frozenset(("jailbreak attack", "jailbreak attacks")) in pairs
    assert frozenset(("jailbreak attack", "LLM jailbreak attack")) in pairs
    assert frozenset(("AdvBench behavior dataset", "AdvBench Harmful Behaviors")) in pairs
    assert all(item["left"]["canonical_id"] != item["right"]["canonical_id"] for item in result["items"])
    assert result["summary"]["model_calls"] == 0
    assert all(path.read_bytes() == before for path, before in immutable.items())
    assert hashlib.sha256(raw.read_bytes()).hexdigest() == sid
    assert db.conn.execute("SELECT count(*) FROM wiki_pages").fetchone()[0] == 7
    subset = next(item for item in result["items"] if item["type"] == "dataset")
    assert subset["warnings"] and "概率" in result["summary"]["score_note"]


def test_formatting_plural_and_acronym_signals(library):
    config, _, _, add, _, _ = library
    add("ABC Method")
    add("ＡＢＣ　Method")
    add("GCG")
    add("Greedy Coordinate Gradient")
    result = candidates(config, {})
    assert frozenset(("ABC Method", "ＡＢＣ　Method")) in names(result)
    acronym = next(item for item in result["items"] if frozenset((item["left"]["name"], item["right"]["name"])) == frozenset(("GCG", "Greedy Coordinate Gradient")))
    assert any(reason["code"] == "acronym" for reason in acronym["reasons"])
    assert acronym["warnings"]
    assert formatting_key("ＡＢＣ—Method") == formatting_key("abc-method")


@pytest.mark.parametrize("first,second", [
    ("LoRA", "QLoRA"), ("LoRA", "LoRA++"), ("C", "C++"), ("C++", "C#"),
    ("AutoDAN-GA", "AutoDAN-HGA"), ("Llama-2", "Llama-3"),
    ("AutoDAN", "AutoDAN-GA"), ("AutoDAN", "AutoDAN-HGA"),
    ("Data v1", "Data v2"), ("Method 4-bit", "Method 8-bit"),
    ("Benchmark v1.1", "Benchmark v1-1"), ("Benchmark v1.1", "Benchmark v11"),
    ("Method", "Method without attention"), ("Method w/o attention", "Method"),
    ("BERT base", "BERT large"), ("Model", "Model v2"),
])
def test_explicit_variants_are_not_duplicate_candidates(library, first, second):
    config, _, _, add, _, _ = library
    add(first)
    add(second)
    assert hard_variant_conflict(first, second)
    assert candidates(config, {})["total"] == 0


@pytest.mark.parametrize("first,second", [
    ("GCG", "GCG attack"), ("LoRA++", "LoRA++ attack"),
    ("Llama–2", "Llama-2"), ("Dataset v1", "Dataset V1"),
    ("ABC 4-bit", "ABC 4 bit"), ("Method without attention", "Method w/o attention"),
])
def test_variant_protection_does_not_reject_equal_variants(first, second):
    assert not hard_variant_conflict(first, second)


def test_decimal_and_hyphen_version_are_not_typographic_aliases():
    assert formatting_key("Benchmark v1.1") == formatting_key("Benchmark v1-1")
    assert hard_variant_conflict("Benchmark v1.1", "Benchmark v1-1")
    assert not hard_variant_conflict("Benchmark v1.1", "Ｂｅｎｃｈｍａｒｋ Ｖ１．１")


def test_same_name_cross_type_never_proposes_merge(library):
    config, _, _, add, _, _ = library
    add("GCG", "method")
    add("GCG attack", "topic")
    assert candidates(config, {})["total"] == 0


@pytest.mark.parametrize("first,second", [
    ("LLM-based Diversification", "LLM-based Mutation"),
    ("DAN Initialization", "Handcrafted DAN"),
    ("AutoDAN-GA", "Hierarchical GA"),
])
def test_shared_generic_acronym_inside_different_methods_is_not_enough(library, first, second):
    config, _, _, add, _, _ = library
    add(first)
    add(second)
    assert candidates(config, {})["total"] == 0


def test_inventory_is_manifest_intersection_not_all_old_files(library):
    config, db, manifest, add, _, save = library
    active = add("GCG")
    stale = add("GCG attack")
    manifest["excluded_paths"] = [stale[3]["path"]]
    manifest["pages"].append({"id": "method:missing", "type": "method", "title": "GCG method", "path": "wiki/methods/missing.md"})
    save()
    inventory = entity_inventory(config)
    assert [item["canonical_id"] for item in inventory] == [active[0]]
    assert stale[1].exists() and db.conn.execute("SELECT count(*) FROM wiki_pages").fetchone()[0] == 2
    assert candidates(config, {})["total"] == 0


def test_missing_database_or_manifest_does_not_create_a_library(tmp_path):
    config = Config(root=tmp_path, **deepcopy(DEFAULT_CONFIG))
    assert entity_inventory(config) == []
    assert candidates(config, {})["total"] == 0
    assert not config.db_path.exists()
    assert not (tmp_path / "data").exists()


def test_rejection_is_context_bound_and_pair_id_is_order_independent(library):
    config, _, _, add, _, _ = library
    add("GCG")
    second = add("GCG attack")
    item = candidates(config, {})["items"][0]
    assert pair_key(item["left"]["canonical_id"], item["right"]["canonical_id"]) == pair_key(item["right"]["canonical_id"], item["left"]["canonical_id"])
    assert pair_fingerprint(item["left"], item["right"]) == pair_fingerprint(item["right"], item["left"])
    policy = {"decisions": {item["pair_id"]: {"status": "rejected", "fingerprint": item["fingerprint"]}}}
    rejected = candidates(config, policy)
    assert rejected["total"] == 0 and rejected["summary"]["rejected_hidden"] == 1
    second[1].write_text(second[1].read_text() + "\nAn additional context paragraph.\n")
    current = candidates(config, policy)
    assert current["total"] == 1
    assert current["items"][0]["decision_stale"]
    assert current["items"][0]["fingerprint"] != item["fingerprint"]


def test_query_type_and_limits_are_only_review_filters(library):
    config, _, _, add, _, _ = library
    add("GCG", "method")
    add("GCG attack", "method", display="梯度攻击（GCG attack）")
    add("jailbreak attack", "topic")
    add("jailbreak attacks", "topic")
    assert candidates(config, {}, query="梯度", kind="method")["total"] == 1
    assert candidates(config, {}, kind="dataset")["total"] == 0
    limited = candidates(config, {}, limit=1)
    assert len(limited["items"]) == 1 and limited["total"] == 2


def test_specific_pair_lookup_ignores_list_limit_and_matches_list_contract(library):
    config, _, _, add, _, _ = library
    add("GCG", "method")
    add("GCG attack", "method")
    add("jailbreak attack", "topic")
    add("jailbreak attacks", "topic")
    whole = candidates(config, {})["items"]
    omitted = next(item for item in whole if item["pair_id"] != candidates(config, {}, limit=1)["items"][0]["pair_id"])
    assert find_candidate(config, {}, omitted["pair_id"]) == omitted
    assert pair_candidate(config, {}, omitted["left"]["canonical_id"], omitted["right"]["canonical_id"]) == omitted
    decision = {"decisions": {omitted["pair_id"]: {"status": "rejected", "fingerprint": omitted["fingerprint"]}}}
    assert find_candidate(config, decision, omitted["pair_id"]) is None
    assert find_candidate(config, decision, omitted["pair_id"], include_rejected=True)["decision_rejected"]
    assert find_candidate(config, {}, "pair:unknown") is None


def test_specific_pair_does_not_compare_every_other_name(library):
    config, _, _, add, _, _ = library
    add("GCG", "method")
    add("GCG attack", "method")
    for index in range(12):
        add("Unrelated Entity " + str(index))
    entities = {item["name"]: item for item in entity_inventory(config)}
    key = pair_key(entities["GCG"]["canonical_id"], entities["GCG attack"]["canonical_id"])
    from researchwiki.wiki import entity_candidates
    original = entity_candidates._compare_names
    with patch("researchwiki.wiki.entity_candidates._compare_names", wraps=original) as compare:
        assert find_candidate(config, {}, key)
    assert compare.call_count == 1


def supported_claim(sid, quote, start=0):
    return {"claim_id": "claim:one", "source_id": sid, "statement": quote,
            "entities": [{"type": "method", "name": "GCG"}],
            "verification": {"status": "supported", "method": "deterministic_extractive",
                             "verifier_version": VERIFIER_VERSION, "context_integrity": "complete"},
            "evidence": {"page_number": 1, "char_start": start, "char_end": start + len(quote), "quote": quote}}


def test_evidence_revalidates_hash_and_exact_slice_without_promoting_keyword(library):
    config, _, _, add, source, _ = library
    quote = "GCG uses the coordinate gradient to optimize the attack."
    sid, raw = source(quote + "\n\nA source definition of GCG attack.")
    add("GCG", source_ids=[sid], claims=[supported_claim(sid, quote)])
    entity = entity_inventory(config)[0]
    evidence = entity_evidence(config, entity)
    assert {item["kind"] for item in evidence} == {"supported", "raw_excerpt"}
    raw_text = raw.read_text()
    for item in evidence:
        assert item["source_hash"] == item["source_id"] == sid
        assert item["source_hash_verified"] is True
        assert item["source_title"] == "A Grounded Study"
        assert raw_text[item["char_start"]:item["char_end"]] == item["text"]
    excerpt = next(item for item in evidence if item["kind"] == "raw_excerpt")
    assert excerpt["verification_status"] == "not_reviewed" and "不是已审核" in excerpt["note"]
    raw.write_text(raw_text + "altered")
    assert entity_evidence(config, entity_inventory(config)[0]) == []


def test_entity_evidence_preserves_historical_parser_and_rejects_stale_identity(library, monkeypatch):
    from urllib.parse import parse_qs, urlsplit
    from researchwiki.models import Page, ParsedDocument
    from researchwiki.parsing import ParserAdapter, register_parser
    from researchwiki.parsing import registry
    from researchwiki.web.app import _public_evidence

    monkeypatch.setattr(registry, "_PARSERS", {})
    config, _, _, add, source, save = library
    quote = "GCG uses the coordinate gradient to optimize the attack."
    sid, _ = source("LAYOUT HEADER\n" + quote)

    def custom_layout(path):
        text = path.read_text().replace("LAYOUT HEADER\n", "")
        return ParsedDocument(text, [Page(1, text)])

    identity = {"parser_id": "entity-layout", "parser_version": "text-paragraphs-1"}
    register_parser(ParserAdapter(identity["parser_id"], identity["parser_version"], (".txt",), custom_layout))
    cache = config.root / "data" / "extractions" / (sid + ".json")
    cache.parent.mkdir(parents=True, exist_ok=True)
    payload = {"title": "A Grounded Study", "source_hash": sid, "extraction_meta": identity}
    cache.write_text(json.dumps(payload))
    claim = supported_claim(sid, quote)
    claim["evidence"].update(identity)
    _, _, _, page = add("GCG", source_ids=[sid], claims=[claim])

    # The current auto backend has different offsets; evidence must use the
    # historical adapter, even when it shares the builtin text version.
    evidence = entity_evidence(config, entity_inventory(config)[0])
    assert {item["kind"] for item in evidence} == {"supported", "raw_excerpt"}
    assert all(item["parser_id"] == identity["parser_id"] and
               item["parser_version"] == identity["parser_version"] and
               quote[item["char_start"]:item["char_end"]] == item["text"] for item in evidence)
    for item in evidence:
        query = parse_qs(urlsplit(_public_evidence(config, item)["evidence_url"]).query)
        assert query["parser_id"] == [identity["parser_id"]]
        assert query["parser_version"] == [identity["parser_version"]]

    page["claims"][0]["evidence"]["parser_id"] = "text"
    save()
    assert [item["kind"] for item in entity_evidence(config, entity_inventory(config)[0])] == ["raw_excerpt"]
    page["claims"][0]["evidence"].update(identity)
    save()
    assert any(item["kind"] == "supported" for item in entity_evidence(config, entity_inventory(config)[0]))
    register_parser(ParserAdapter(identity["parser_id"], "layout-v2", (".txt",), custom_layout), replace=True)
    assert entity_evidence(config, entity_inventory(config)[0]) == []
    register_parser(ParserAdapter(identity["parser_id"], identity["parser_version"], (".txt",), custom_layout), replace=True)
    payload["source_hash"] = "0" * 64
    cache.write_text(json.dumps(payload))
    assert entity_evidence(config, entity_inventory(config)[0]) == []


def test_invalid_supported_quote_can_only_return_unreviewed_excerpt(library):
    config, _, _, add, source, _ = library
    text = "GCG is a named method in this source."
    sid, _ = source(text)
    add("GCG", source_ids=[sid], claims=[supported_claim(sid, "GCG fabricated success rate.")])
    evidence = entity_evidence(config, entity_inventory(config)[0])
    assert len(evidence) == 1 and evidence[0]["kind"] == "raw_excerpt"


def test_revoked_current_review_does_not_inherit_manifest_approval(library):
    config, _, _, add, source, _ = library
    quote = "GCG uses the coordinate gradient to optimize the attack."
    sid, _ = source(quote)
    claim = supported_claim(sid, quote)
    add("GCG", source_ids=[sid], claims=[claim])
    claim_path = config.root / "data" / "claims" / (sid + ".json")
    claim_path.parent.mkdir(parents=True, exist_ok=True)
    revised = deepcopy(claim)
    revised["verification"]["status"] = "pending_review"
    claim_path.write_text(json.dumps({"source_id": sid, "claims": [revised]}))
    inventory = entity_inventory(config)
    assert inventory[0]["supported_claims_count"] == 0
    assert all(value["kind"] == "raw_excerpt" for value in entity_evidence(config, inventory[0]))


def test_raw_excerpt_matches_pdf_style_line_wrap_without_changing_offsets(library):
    config, _, _, add, source, _ = library
    sid, raw = source("The GCG\nattack uses an optimization procedure.")
    add("GCG attack", source_ids=[sid])
    row = entity_evidence(config, entity_inventory(config)[0])[0]
    assert row["match_term"] == "GCG attack"
    assert raw.read_text()[row["char_start"]:row["char_end"]] == row["text"]


def test_stale_or_inactive_entity_has_no_current_evidence(library):
    config, _, manifest, add, source, save = library
    sid, _ = source("GCG is a named method in this source.")
    _, path, _, page = add("GCG", source_ids=[sid])
    entity = entity_inventory(config)[0]
    path.write_text(path.read_text() + "\nChanged page context.")
    assert entity_evidence(config, entity) == []
    manifest["excluded_paths"] = [page["path"]]
    save()
    assert entity_evidence(config, entity_inventory(config)[0] if entity_inventory(config) else entity) == []


def test_inventory_counts_entity_related_pending_claims_and_supported_claims(library):
    config, _, _, add, source, _ = library
    quote = "GCG uses the coordinate gradient to optimize the attack."
    sid, _ = source(quote)
    claim = supported_claim(sid, quote)
    add("GCG", source_ids=[sid], claims=[claim])
    path = config.root / "data" / "claims" / (sid + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = {"claim_id": "claim:two", "entities": [{"type": "method", "name": "GCG"}],
               "verification": {"status": "pending_review"}}
    unrelated = {"claim_id": "claim:three", "entities": [{"type": "method", "name": "Another"}],
                 "verification": {"status": "supported"}}
    path.write_text(json.dumps({"source_id": sid, "claims": [claim, pending, unrelated]}))
    inventory = entity_inventory(config)
    assert inventory[0]["claims_count"] == 2
    assert inventory[0]["supported_claims_count"] == 1


def test_definition_discovery_finds_distinctive_dataset_anchor(library):
    config, _, _, add, source, _ = library
    sid, raw = source("The AdvBench dataset contains Harmful Behaviors used for evaluation.")
    add("AdvBench Harmful Behaviors", "dataset", source_ids=[sid])
    evidence = entity_evidence(config, entity_inventory(config)[0])
    assert len(evidence) == 1 and evidence[0]["match_term"] == "AdvBench"
    assert evidence[0]["text"] == raw.read_text()
