"""Regression coverage for journal mastheads, placeholder values and readable Wiki sections."""
from types import SimpleNamespace
import pytest

from researchwiki.extraction.basic import extract_basic
from researchwiki.extraction.bibliography import is_journal_masthead, extract_bibliography
from researchwiki.extraction.quality import suspicious_title
from researchwiki.extraction.evidence import clean_reading_text
from researchwiki.extraction.paper import _entities
from researchwiki.models import EntityMention
from researchwiki.parsing.pdf import parse_file


@pytest.mark.parametrize("value", ["Information Fusion", "Information Fusion 112 (2025) 102999",
                                    "Information Sciences", "Pattern Recognition"])
def test_journal_headers_are_not_title_candidates(value):
    assert is_journal_masthead(value)
    assert suspicious_title(value)


def test_real_title_may_start_with_journal_name():
    assert not is_journal_masthead("Information Fusion for Multimodal Learning")
    assert not suspicious_title("Information Fusion for Multimodal Learning")


def test_pdf_masthead_does_not_outrank_actual_title(tmp_path):
    pymupdf = pytest.importorskip("pymupdf")
    path = tmp_path / "example.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((45, 45), "Information Fusion", fontsize=24)
        page.insert_text((45, 110), "Geometric Alignment for Multimodal Learning", fontsize=17)
        page.insert_text((45, 145), "Alice Researcher", fontsize=11)
        page.insert_text((45, 180), "Abstract", fontsize=11)
        page.insert_text((45, 200), "We study reliable geometric alignment.", fontsize=10)
        doc.set_metadata({"title": "Information Fusion"})
        doc.save(path)
    parsed = parse_file(path)
    bib = extract_bibliography(parsed, path)
    assert bib["title"] == "Geometric Alignment for Multimodal Learning"
    assert bib["provenance"]["title"]["evidence"]
    assert extract_basic(parsed, path).title == bib["title"]


def test_placeholder_filter_is_not_a_keyword_blacklist():
    assert clean_reading_text("application") == ""
    assert clean_reading_text(" explicit mechanism. ") == ""
    assert clean_reading_text("application\n\n用于多模态检测") == "用于多模态检测"
    assert clean_reading_text("The application preserves geometry.") == "The application preserves geometry."
    entity = _entities([EntityMention(name="Demo", role="application", principle="explicit mechanism"),
                        EntityMention(name="Demo", role="用于多模态检测")])[0]
    assert entity.role == "用于多模态检测"
    assert entity.principle == ""


def test_wiki_groups_pending_notes_without_promoting_relations(monkeypatch):
    from researchwiki.wiki import applications
    source = SimpleNamespace(source_id="source", paper=SimpleNamespace(
        title="Example Paper", research_problem="研究任务内容", methods=[], datasets=[]))
    spec = {"type": "method", "contributors": [(source, None, "application")]}
    monkeypatch.setattr(applications, "_roles", lambda *args: {"source": {}})
    monkeypatch.setattr(applications, "current_details", lambda *args: [
        ({"field": "principle", "text": "显式建模几何关系"}, "[原文第 2 页](/api/evidence)")])
    rendered = "\n".join(applications.render_studies(spec, None, str))
    assert "### [[paper:source|Example Paper]]" in rendered
    assert "相关文献 · 关系类型待核验" in rendered
    assert "阅读解读（待核验）" in rendered
    assert "基本原理：显式建模几何关系" in rendered
    assert "原文第 2 页" in rendered
    assert "application" not in rendered
    assert "基本原理（待核验）" not in rendered
