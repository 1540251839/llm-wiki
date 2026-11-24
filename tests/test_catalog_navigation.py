import hashlib
import json

from researchwiki.app import ingest, rebuild
from researchwiki.compilation import CompilationService
from researchwiki.config import load_config


def test_basic_catalog_headings_are_source_bound_navigation(tmp_path):
    config = load_config(tmp_path)
    title = "Evaluation of Multilingual Functional Tests"
    source = tmp_path / "article.txt"
    source.write_text("Title: " + title + "\nAuthors: Dana Mills\nYear: 2022\n"
                      "Abstract: This study discusses functional tests and benchmark coverage "
                      "for multilingual systems. 本文研究情感分析任务。\n1. Introduction\n", encoding="utf-8")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    path = tmp_path / "data" / "catalog" / (digest + ".json")
    path.parent.mkdir(parents=True)
    record = {"source_hash": digest, "title": title, "url": "https://example.org/article",
              "authors": ["Dana Mills"], "year": 2022, "headings": [
                  {"type": "method", "name": "功能测试", "phrase": "functional tests"},
                  {"type": "topic", "name": "情感分析", "phrase": "情感分析"},
                  {"type": "dataset", "name": "Wrong set", "phrase": "absent corpus"},
                  {"type": "topic", "name": "Invalid prefix", "phrase": "multi"},
              ]}
    path.write_text(json.dumps(record))
    result = ingest(config, source, quality_mode="basic")
    assert result["status"] == "indexed"
    compiler = CompilationService(config)
    manifest = compiler.manifest()
    assert {p["title"] for p in manifest["pages"]} == {title, "功能测试", "情感分析"}
    assert all(p["claims"] == [] for p in manifest["pages"])
    cache = tmp_path / "data" / "extractions" / (digest + ".json")
    assert json.loads(cache.read_text())["methods"] == []
    assert rebuild(config).get("compiled_pages_paused", 0) == 0
    record["headings"] = []
    path.write_text(json.dumps(record))
    assert compiler.inventory()["input_digest"] != manifest["input_digest"]
    assert compiler.run()["status"] == "succeeded"
    assert [p["title"] for p in compiler.manifest()["pages"]] == [title]
