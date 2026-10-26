"""Structural retrieval chunks remain exact, complete and safely extensible."""
import hashlib
import random
import sqlite3

import pytest

from researchwiki.index.database import Database
from researchwiki.index.source_text import chunker_identity, source_chunks
from researchwiki.models import Page
from researchwiki.parsing import parse_file


def assert_coverage(pages, chunks):
    for page in pages:
        covered = set()
        for row in chunks:
            if row["page_number"] != page.number:
                continue
            start, end = row["char_start"], row["char_end"]
            assert page.text[start:end] == row["content"]
            assert row["parent_char_start"] <= start < end <= row["parent_char_end"]
            assert page.text[row["parent_char_start"]:row["parent_char_end"]] == row["parent_content"]
            covered.update(range(start, end))
        assert all(index in covered for index, character in enumerate(page.text) if not character.isspace())


def test_structural_children_preserve_headings_unicode_and_parent_boundaries():
    pages = [Page(1, "# Abstract\n" + "Evidence supports multilingual retrieval. " * 20 +
                  "\n\n# Methods\n" + "NER 方法使用完整原文。 " * 130 +
                  "\n\n# Results\n| Dataset | Accuracy |\n| --- | --- |\n| Demo | 0.85 |\n"),
             Page(2, "# Appendix\n```python\n" + "result = exact_span(source)\n" * 80 + "```\n")]
    chunks = list(source_chunks(pages))
    assert_coverage(pages, chunks)
    assert all(len(row["content"]) <= 512 and len(row["parent_content"]) <= 1600 for row in chunks)
    assert {row["section"] for row in chunks} >= {"Abstract", "Methods", "Results", "Appendix"}
    for row in chunks:
        assert not ("# Abstract" in row["content"] and "# Methods" in row["content"])
        if row["previous_chunk_index"] is not None:
            assert row["previous_chunk_index"] == row["chunk_index"] - 1
    methods = [row for row in chunks if row["section"] == "Methods"]
    assert any(first["char_end"] > second["char_start"] for first, second in zip(methods, methods[1:])
               if first["parent_index"] == second["parent_index"])


def test_hard_fallback_covers_long_identifiers_and_random_boundaries():
    randomizer = random.Random(2718)
    samples = ["x" * 3500, "\n\t   ", "标题\n" + "事实。" * 1200]
    samples.extend("".join(randomizer.choice("abc 数据\n\t。.!-") for _ in range(3200)) for _ in range(12))
    for text in samples:
        pages = [Page(1, text)]
        chunks = list(source_chunks(pages, max_chars=256, overlap_chars=40, parent_chars=768))
        assert_coverage(pages, chunks)
        assert all(0 < len(row["content"]) <= 256 for row in chunks)
        assert len(chunks) < len(text) + 1


def _index(tmp_path, text):
    original = tmp_path / "paper.txt"
    original.write_text(text)
    source_id = hashlib.sha256(original.read_bytes()).hexdigest()
    database = Database(tmp_path / "index.sqlite")
    database.register_source(source_id, str(original), str(original), "text/plain", original.stat().st_size)
    document = parse_file(original)
    database.index_source_chunks(source_id, document.pages, document.parser_version, blocks=document.blocks,
                                 parser_id=document.parser_id)
    return database, source_id, original


def test_parent_neighbor_context_is_verified_and_legacy_index_can_be_rebuilt(tmp_path):
    database, source_id, original = _index(tmp_path, "# Methods\n" + "The ABCTest method preserves evidence. " * 70)
    try:
        assert database.source_index_current(source_id)
        assert not database.source_index_current(source_id, {"max_chars": 256, "overlap_chars": 40, "parent_chars": 768})
        hit = database.search_source_chunks("ABCTest")[0]
        context = database.source_chunk_context(source_id, hit["page_number"], hit["chunk_index"])
        assert context["parent_content"]
        assert context["neighbors"]
        text = original.read_text()
        for row in [context, *context["neighbors"]]:
            assert text[row["char_start"]:row["char_end"]] == row["content"]
            assert row["source_hash_verified"] and row["parser_id"] == "text"
        database.conn.execute("UPDATE source_chunks SET parent_content='invented' WHERE source_id=?", (source_id,))
        database.conn.commit()
        context = database.source_chunk_context(source_id, hit["page_number"], hit["chunk_index"])
        assert context["content"] and context["parent_content"] == ""
        original.write_text(text + " changed")
        assert database.source_chunk_context(source_id, hit["page_number"], hit["chunk_index"]) == {}
        assert database.search_source_chunks("ABCTest") == []
    finally:
        database.close()


def test_migration_preserves_old_rows_and_reindexes_without_models(tmp_path):
    path = tmp_path / "legacy.sqlite"
    with sqlite3.connect(path) as connection:
        connection.execute("""CREATE TABLE source_chunks(id INTEGER PRIMARY KEY,source_id TEXT,page_number INTEGER,
            chunk_index INTEGER,char_start INTEGER,char_end INTEGER,content TEXT,
            UNIQUE(source_id,page_number,chunk_index))""")
        connection.execute("INSERT INTO source_chunks VALUES(1,'legacy',1,0,0,6,'legacy')")
    database = Database(path)
    try:
        assert database.count_source_chunks("legacy") == 1
        assert not database.source_index_current("legacy")
        columns = {row[1] for row in database.conn.execute("PRAGMA table_info(source_chunks)")}
        assert {"parser_id", "parent_content", "chunker_version"} <= columns
        database.delete_source_chunks("legacy")
        assert database.count_source_chunks("legacy") == 0
    finally:
        database.close()


def test_deleting_source_clears_optional_vectors_and_index_identity(tmp_path):
    database, source_id, _ = _index(tmp_path, "Method-specific evidence " * 80)
    try:
        database.conn.execute("CREATE TABLE source_embeddings(source_id TEXT, vector TEXT)")
        database.conn.execute("INSERT INTO source_embeddings VALUES(?,?)", (source_id, "[1,0]"))
        database.conn.commit()
        database.delete_source_chunks(source_id)
        assert not database.source_index_current(source_id)
        assert not database.conn.execute("SELECT * FROM source_embeddings").fetchall()
    finally:
        database.close()


@pytest.mark.parametrize("config", [
    {"max_chars": 12}, {"overlap_chars": 256}, {"parent_chars": 100}, {"max_chars": float("inf")},
])
def test_invalid_chunk_configuration_is_rejected(config):
    with pytest.raises(ValueError):
        chunker_identity(config)
