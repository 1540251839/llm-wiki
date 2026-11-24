import hashlib
import json

import pytest

from researchwiki.app import ingest, parse_only
from researchwiki.config import load_config
from researchwiki.extraction.catalog import load_catalog
from researchwiki.extraction.metadata_refresh import refresh_bibliography
from researchwiki.wiki.manager import parse_frontmatter


@pytest.fixture
def library(tmp_path):
    source = tmp_path / "article.txt"
    source.write_text("Title: A Study of Sentiment in Reviews\nAuthors: Alice Header\nYear: 2017\n"
                      "Abstract\nWe study sentiment analysis in a collection of movie reviews.\n")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    path = tmp_path / "data" / "catalog" / (digest + ".json")
    path.parent.mkdir(parents=True)
    record = {"title": "A Study of Sentiment in Reviews", "year": 2018, "source_hash": digest,
              "authors": ["Alice Researcher", "Bob Example"], "doi": "10.1234/paper.123",
              "url": "https://aclanthology.org/example/", "headings": []}
    path.write_text(json.dumps(record))
    return source, digest, path, record


@pytest.mark.parametrize("bad", [
    {"source_hash": "a" * 64}, {"title": "A Study of Sentiment"}, {"title": "A Study of Sentiment in Reviews II"},
    {"authors": "A. Author"}, {"authors": []}, {"authors": [""]}, {"year": True}, {"year": "2018"},
    {"doi": "not a doi"}, {"url": "http://example.com/p"}, {"url": "https://fred@example.com/p"},
    {"url": "https://example.com:q/p"}, {"url": "bad link"},
])
def test_unbound_catalog_cannot_overwrite_source(tmp_path, library, bad):
    source, digest, path, record = library
    path.write_text(json.dumps({**record, **bad}))
    assert not load_catalog(tmp_path, digest, record["title"])
    paper = parse_only(load_config(tmp_path), source)
    assert (paper.authors, paper.year) == (["Alice Header"], 2017)
    assert "publisher" not in paper.extraction_meta["bibliographic"]


def test_catalog_and_pdf_provenance_survive_ingest_and_refresh(tmp_path, library):
    source, digest, path, record = library
    config = load_config(tmp_path)
    assert load_catalog(tmp_path, digest, "A STUDY of sentiment\nin reviews") == record
    parsed = parse_only(config, source)
    assert (parsed.title, parsed.authors, parsed.year) == (record["title"], record["authors"], record["year"])
    provenance = parsed.extraction_meta["bibliographic"]
    assert provenance["publisher"] == {k: record[k] for k in ("url", "doi", "source_hash")}
    assert provenance["year"]["selected"]["rule"] == provenance["authors"]["rule"] == "publisher_catalog"
    assert provenance["pdf"]["authors"] == ["Alice Header"] and provenance["pdf"]["year"] == 2017
    assert provenance["pdf"]["provenance"]["authors"]["evidence"][0]["quote"] == "Authors: Alice Header"
    ingested = ingest(config, source, quality_mode="basic")
    assert ingested["status"] == "indexed"
    page = next((config.wiki_root / "papers").glob("*.md"))
    front = parse_frontmatter(page.read_text())
    assert (front["doi"], front["doi_source"], front["doi_source_hash"]) == (record["doi"], "publisher_catalog", digest)
    record.pop("doi")
    record.update(year=2019, authors=["Alice Researcher", "Bob Example", "Charles Example"])
    path.write_text(json.dumps(record))
    repaired = refresh_bibliography(config, [digest], apply=True)
    assert repaired["items"][0]["new"]["year"] == 2019
    assert not {"doi", "doi_source", "doi_source_hash"}.intersection(parse_frontmatter(page.read_text()))
    assert not refresh_bibliography(config, [digest])["changed_count"]


def test_deep_and_focused_extraction_keep_catalog_bibliography(tmp_path, library):
    source, digest, _, record = library

    class LocalModel:
        enabled = True

        def structured(self, *_args, **_kwargs):
            return {"title": "Another Title", "year": 1990, "authors": ["Another Author"],
                    "methods": [{"name": "Review Analysis", "description": "分析影评。"}],
                    "research_problem": "分析文本中的情感。", "methodology": "对影评进行分析。"}

    config = load_config(tmp_path)
    parsed = parse_only(config, source, llm_client=LocalModel(), mode="standard")
    assert (parsed.title, parsed.authors, parsed.year) == (record["title"], record["authors"], record["year"])
    assert parsed.extraction_meta["bibliographic"]["publisher"]["source_hash"] == digest
    assert ingest(config, source, quality_mode="standard", llm_client=LocalModel())["status"] == "indexed"
    assert ingest(config, source, quality_mode="standard", llm_client=LocalModel(),
                  resume=True, focus="method")["status"] == "indexed"
    cached = json.loads((tmp_path / "data" / "extractions" / (digest + ".json")).read_text())
    assert cached["extraction_meta"]["bibliographic"] == parsed.extraction_meta["bibliographic"]
