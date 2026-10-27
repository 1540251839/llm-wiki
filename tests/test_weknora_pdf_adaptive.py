"""Adaptive PDF/RAG regression tests; all models are offline."""
import hashlib

import pytest

from researchwiki.index.adaptive_chunker import (
    Chunk, SplitConfig, profile_document, select_strategy, split_parent_child,
    split_with_diagnostics, validate_chunks,
)
from researchwiki.index.database import Database
from researchwiki.index.source_text import chunker_identity, source_chunks
from researchwiki.models import Page
from researchwiki.parsing import parse_file


def test_weknora_profile_and_strategy_chain():
    paper = (
        "# Abstract\n" + "Introduction text. " * 25 +
        "\n\n# Introduction\n" + "Background text. " * 30 +
        "\n\n# Method\n" + "Our evidence-aware method. " * 30 +
        "\n\n# Experiments\n" + "We report results. " * 30
    )
    profile = profile_document(paper)
    assert profile.heading_count == 4
    assert select_strategy(profile)[0] == "heading"
    chunks, diagnostic = split_with_diagnostics(paper, SplitConfig(256, 30, "auto"))
    assert chunks and diagnostic.selected_tier in {"heading", "legacy"}
    assert "heading" in diagnostic.tier_chain
    assert all(paper[c.start:c.end] == c.content for c in chunks)
    assert any("Method" in c.context_header for c in chunks)


def test_heuristics_choose_numerical_and_chapter_markers():
    source = ("\n\n".join([
        "Chapter 1: Overview\n" + "a " * 100,
        "Chapter 2: The Method\n" + "b " * 100,
        "Chapter 3: Findings\n" + "c " * 100,
    ]))
    profile = profile_document(source)
    assert profile.chapter_markers >= 3
    assert select_strategy(profile)[0] == "heuristic"
    chunks, diagnostics = split_with_diagnostics(source, SplitConfig(220, 20, "auto"))
    assert "heuristic" in diagnostics.tier_chain
    assert chunks and all(source[c.start:c.end] == c.content for c in chunks)


def test_weknora_validator_rejection_rules_and_legacy_alias():
    assert validate_chunks([], 500, 100) == "no chunks produced"
    assert validate_chunks([Chunk("x" * 300, 0, 300)], 300, 100) == "single chunk for large document"
    assert validate_chunks([Chunk("x" * 240, 0, 240),
                            Chunk("y" * 100, 240, 340)], 340, 100) == "chunk exceeds 2x target size"
    assert select_strategy(None, "recursive") == ["legacy"]
    assert select_strategy(None, "legacy") == ["legacy"]
    with pytest.raises(ValueError):
        SplitConfig(128, 16, "made-up")


def test_parent_child_maintains_exact_offsets_for_cjk_and_headings():
    text = (
        "# Introduction\n" + "真实文本保持原始位置。 " * 60 +
        "\n\n## Methods\n" + "NER 与 EDL 可结合。 " * 120 +
        "\n\n## Experiments\n" + "PHEME 对照实验。 " * 85
    )
    parents, children, diagnostic = split_parent_child(
        text, SplitConfig(768, 80, "auto"), SplitConfig(192, 38, "auto"))
    assert parents and children and diagnostic.tier_chain
    covered = set()
    for child, parent_idx in children:
        parent = parents[parent_idx]
        assert text[child.start:child.end] == child.content
        assert parent.start <= child.start < child.end <= parent.end
        assert text[parent.start:parent.end] == parent.content
        assert len(child.content) <= 384  # no 2x-target violation for ordinary prose
        covered.update(range(child.start, child.end))
    assert all(i in covered for i, character in enumerate(text) if not character.isspace())


def test_source_chunk_adaptive_integration_and_header_separate_from_quote(tmp_path):
    text = (
        "# Abstract\n" + "Background. " * 65 +
        "\n\n# Methods\n" + "A method uses evidence. " * 75 +
        "\n\n# Results\n" + "The method succeeds. " * 70
    )
    pages = [Page(1, text)]
    chunks = list(source_chunks(pages, max_chars=256, overlap_chars=40,
                                parent_chars=896, child_chars=192, strategy="auto"))
    assert chunks
    assert all(text[x["char_start"]:x["char_end"]] == x["content"] for x in chunks)
    assert all(text[x["parent_char_start"]:x["parent_char_end"]] == x["parent_content"]
               for x in chunks)
    assert any(x["context_header"] for x in chunks)
    assert all(x["splitter_tier"] in {"heading", "heuristic", "legacy"} for x in chunks)
    assert any("Methods" in x["context_header"] for x in chunks)

    path = tmp_path / "paper.txt"
    path.write_text(text)
    source_id = hashlib.sha256(path.read_bytes()).hexdigest()
    db = Database(tmp_path / "index.sqlite")
    try:
        db.register_source(source_id, str(path), str(path), "text/plain", path.stat().st_size)
        parsed = parse_file(path)
        cfg = {"max_chars": 256, "overlap_chars": 40,
               "parent_chars": 896, "child_chars": 192, "strategy": "auto"}
        assert db.index_source_chunks(source_id, parsed.pages, parsed.parser_version, cfg,
                                      parsed.blocks, parsed.parser_id)
        assert db.source_index_current(source_id, cfg)
        hit = db.search_source_chunks("evidence")[0]
        assert hit["source_hash_verified"]
        assert hit["context_header"]
        assert hit["chunker_version"] == chunker_identity(cfg)
        assert text[hit["char_start"]:hit["char_end"]] == hit["content"]
        assert db.conn.execute(
            "SELECT COUNT(*) FROM source_parent_chunks WHERE source_id=?", (source_id,)
        ).fetchone()[0] > 0
        assert hit["parent_chunk_id"]
        # Parent corruption must not invalidate a true matched child.
        db.conn.execute(
            """UPDATE source_parent_chunks SET content='fabricated parent'
               WHERE source_id=? AND page_number=? AND parent_index=?""",
            (source_id, hit["page_number"], hit["parent_index"]),
        )
        db.conn.commit()
        verified = db.source_chunk_context(source_id, hit["page_number"], hit["chunk_index"])
        assert verified["content"] == hit["content"]
        assert verified["parent_content"] == ""
        assert not db.source_index_current(source_id, {**cfg, "child_chars": 256})
    finally:
        db.close()


def test_layout_parser_is_opt_in_and_keeps_existing_identity(tmp_path):
    try:
        import pymupdf
    except ImportError:
        pytest.skip("PyMuPDF is required for PDF adapter tests")
    path = tmp_path / "two-columns.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=620, height=800)
        page.insert_text((50, 60), "A Study of Reliable Documents", fontsize=18)
        page.insert_text((50, 110), "1 Introduction", fontsize=14, fontname="hebo")
        page.insert_text((50, 150), "Left column paragraph one.", fontsize=11)
        page.insert_text((50, 180), "Left column paragraph two.", fontsize=11)
        page.insert_text((340, 110), "2 Method", fontsize=14, fontname="hebo")
        page.insert_text((340, 150), "Right column paragraph one.", fontsize=11)
        page.insert_text((340, 180), "Right column paragraph two.", fontsize=11)
        pdf.save(str(path))
    original = parse_file(path)
    layout = parse_file(path, backend="pymupdf-layout")
    assert original.parser_id == "pymupdf"
    assert layout.parser_id == "pymupdf-layout"
    assert original.parser_version != layout.parser_version
    assert layout.pages[0].text.index("Left column paragraph two") < (
        layout.pages[0].text.index("Right column paragraph one"))
    assert layout.quality["signals"]["layout_reordered_pages"] >= 1
    assert layout.quality["signals"]["layout_heading_candidates"] >= 1
    assert "# 1 Introduction" in layout.markdown or "## 1 Introduction" in layout.markdown
    for block in layout.blocks:
        assert layout.pages[block.page - 1].text[block.char_start:block.char_end] == block.text


def test_chunk_preview_cli_is_read_only_and_shows_diagnostics(tmp_path, capsys):
    import json
    from researchwiki.cli import main

    path = tmp_path / "sample.txt"
    path.write_text("# Abstract\n" + "Background. " * 40 +
                    "\n# Methods\n" + "Technical method. " * 60 +
                    "\n# Experiments\n" + "Benchmarks. " * 45)
    main(["--root", str(tmp_path), "chunk-preview", str(path),
          "--strategy", "auto", "--limit", "2"])
    report = json.loads(capsys.readouterr().out)
    assert report["parser_id"] == "text"
    assert report["settings"]["strategy"] == "auto"
    assert report["diagnostics"][0]["tier_chain"]
    assert report["child_count"] >= len(report["chunks"]) > 0
    assert not (tmp_path / "data" / "researchwiki.db").exists()
