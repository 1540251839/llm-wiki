"""Alias reconciliation preserves source facts rather than hiding duplicate UI rows."""

import hashlib
import json
import os
from unittest.mock import patch

from fastapi.testclient import TestClient

from researchwiki.app import initialize, rebuild
from researchwiki.compilation import CompilationService
from researchwiki.config import load_config
from researchwiki.graph.research import project_research_graph
from researchwiki.index.database import Database
from researchwiki.models import EntityMention, StructuredPaper
from researchwiki.web import create_app
from researchwiki.wiki.manager import NOTE_START, parse_frontmatter


def add_alias_source(config, title, method, topic):
    method_fact = f"{method} is used to adapt the language model in {title}."
    topic_fact = f"{topic} is used to extract names in {title}."
    text = f"{title}\n\n{method_fact}\n\n{topic_fact}"
    digest = hashlib.sha256(text.encode()).hexdigest()
    raw = config.root / "raw" / "papers" / (digest + ".txt")
    raw.write_text(text, encoding="utf-8")
    paper = StructuredPaper(
        title=title, source_hash=digest, source_path=str(raw),
        abstract="A source-grounded language adaptation study.",
        methods=[EntityMention(method, name_zh="低秩适应")], topics=[topic],
        claims=[
            {"statement": method_fact, "claim_type": "method_usage",
             "entities": [{"type": "method", "name": method}]},
            {"statement": topic_fact, "claim_type": "topic",
             "entities": [{"type": "topic", "name": topic}]},
        ],
    )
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


def paper_facts(manifest):
    return {
        (claim["source_id"], claim["claim_id"], claim["statement"],
         span["page_number"], span["char_start"], span["char_end"], span["quote"])
        for page in manifest["pages"] if page["type"] == "paper"
        for claim, span in zip(page["claims"], page["evidence"])
    }


def test_recompile_merges_aliases_and_keeps_facts_notes_and_source_bytes(tmp_path):
    config = load_config(tmp_path)
    initialize(config)
    first = add_alias_source(config, "Alias Study Alpha", "LoRA", "Named Entity Recognition")
    second = add_alias_source(config, "Alias Study Beta", "Low-Rank Adaptation (LoRA)", "Named Entity Recognition (NER)")
    immutable = {path: path.read_bytes() for path in (*first, *second)}
    service = CompilationService(config)
    # Reproduce the pre-fix split from the same exact source caches.
    with patch("researchwiki.wiki.entities.DEFAULT_ALIASES", []), \
            patch("researchwiki.compilation.project_automatic_merges", return_value=([], [])):
        old_report = service.run()
        assert old_report["status"] == "succeeded", old_report
        old_manifest = service.manifest()
        assert old_report["page_types"] == {"paper": 2, "method": 2, "topic": 2}
    facts = paper_facts(old_manifest)
    assert len(facts) == 4
    duplicate = next(page for page in old_manifest["pages"] if page["title"] == "Low-Rank Adaptation (LoRA)")
    duplicate_path = tmp_path / duplicate["path"]
    duplicate_path.write_text(duplicate_path.read_text().replace(NOTE_START + "\n\n", NOTE_START + "\n旧名称页上的个人笔记。\n"))
    duplicate_before = duplicate_path.read_bytes()
    canonical = next(page for page in old_manifest["pages"] if page["title"] == "LoRA")
    canonical_path = tmp_path / canonical["path"]
    canonical_path.write_text(canonical_path.read_text().replace(NOTE_START + "\n\n", NOTE_START + "\n保留规范页的笔记。\n"))

    preview = service.inventory()
    assert preview["input_digest"] != old_report["input_digest"]
    result = service.run()
    assert result["status"] == "succeeded", result
    assert result["page_types"] == {"paper": 2, "method": 1, "topic": 1}
    manifest = service.manifest()
    assert paper_facts(manifest) == facts
    assert all(path.read_bytes() == original for path, original in immutable.items())
    assert duplicate_path.read_bytes() == duplicate_before
    assert duplicate["path"] in manifest["excluded_paths"]
    method = next(page for page in manifest["pages"] if page["type"] == "method")
    assert method["id"] == canonical["id"] and method["path"] == canonical["path"]
    assert method["display_title"] == "低秩适配（LoRA）"
    assert "Low-Rank Adaptation (LoRA)" in method["aliases"]
    assert len(method["sources"]) == 2 and len(method["claim_ids"]) == 2
    assert "保留规范页的笔记。" in canonical_path.read_text()
    assert "旧名称页上的个人笔记。" not in canonical_path.read_text()
    for page in manifest["pages"]:
        for span in page["evidence"]:
            source = tmp_path / span["source_path"]
            assert source.read_text()[span["char_start"]:span["char_end"]] == span["quote"]
    indexed = rebuild(config)
    assert indexed["compiled_pages_paused"] == 0
    db = Database(config.db_path)
    try:
        assert len(db.list_wiki_pages(query="Low-Rank Adaptation", page_type="method")) == 1
        assert len(db.list_wiki_pages(query="NER", page_type="topic")) == 1
        assert db.conn.execute("SELECT count(*) FROM wiki_pages WHERE path=?", (str(duplicate_path),)).fetchone()[0] == 0
        graph = project_research_graph(db, tmp_path, center="__all__")
        assert graph["node_types"] == {"PAPER": 2, "METHOD": 1, "TOPIC": 1}
        assert len(graph["edges"]) == 4
        graph_method = next(node for node in graph["nodes"] if node["type"] == "METHOD")
        assert "Low-Rank Adaptation (LoRA)" in graph_method["aliases"]
    finally:
        db.close()
    replay = service.run()
    assert replay["content_digest"] == result["content_digest"]
    assert not replay["changes"]["updated"]


def test_chinese_alias_api_search_finds_the_single_canonical_page(tmp_path):
    config = load_config(tmp_path)
    initialize(config)
    add_alias_source(config, "Search Alias Study", "Low-Rank Adaptation (LoRA)", "Named Entity Recognition (NER)")
    assert CompilationService(config).run()["status"] == "succeeded"
    rebuild(config)
    with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "", "OPENAI_API_KEY": "", "MOONSHOT_API_KEY": ""}):
        with TestClient(create_app(tmp_path)) as client:
            value = client.get("/api/wiki/pages", params={"q": "低秩适应", "type": "method"}).json()
            assert value["total"] == 1
            assert value["items"][0]["title"] == "LoRA"
            assert value["items"][0]["display_title"] == "低秩适配（LoRA）"
            detail = client.get("/api/wiki/pages/" + str(value["items"][0]["id"])).json()
            assert "Low-Rank Adaptation (LoRA)" in parse_frontmatter(detail["content"])["aliases"]
