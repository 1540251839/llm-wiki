import copy
from pathlib import Path

import pytest

from researchwiki.app import _apply_header_metadata
from researchwiki.extraction.basic import extract_basic
from researchwiki.extraction.bibliography import extract_bibliography
from researchwiki.models import Page, ParsedDocument, StructuredPaper
from researchwiki.parsing.pdf import parse_file


def document(text):
    return ParsedDocument(text=text, pages=[Page(1, text)])


def test_multiline_title_affiliation_references_and_byline_are_separate():
    text = ("Universal and Transferable Adversarial Attacks\n"
            "on Aligned Language Models\n"
            "Andy Zou1,2, Zifan Wang2, Nicholas Carlini3, Milad Nasr3,\n"
            "J. Zico Kolter1,4, Matt Fredrikson1\n"
            "1Carnegie Mellon University, 2Center for AI Safety\n"
            "Abstract\nA study with findings from related work in 2020.\n"
            "arXiv:2307.15043v2 [cs.CL] 20 Dec 2023\nReferences\nAlice Other (2022)")
    original = document(text)
    before = copy.deepcopy(original)
    paper = extract_basic(original)
    assert paper.title == "Universal and Transferable Adversarial Attacks on Aligned Language Models"
    assert paper.authors == ["Andy Zou", "Zifan Wang", "Nicholas Carlini", "Milad Nasr", "J. Zico Kolter", "Matt Fredrikson"]
    assert paper.year == 2023
    assert original == before
    for field in ("title", "authors"):
        for span in paper.extraction_meta["bibliographic"][field]["evidence"]:
            assert text[span["char_start"]:span["char_end"]] == span["quote"]


def test_conference_publication_precedes_arxiv_first_year():
    text = ("Published as a conference paper at ICLR 2024\n"
            "A Reliable Scientific Study of Language Models\n"
            "Alice Researcher1\nBob Researcher2\n1 University of Example\n"
            "ABSTRACT\nSource abstract.\narXiv:2310.04451v2 [cs.CL] 20 Mar 2024")
    result = extract_bibliography(document(text))
    assert result["title"] == "A Reliable Scientific Study of Language Models"
    assert result["authors"] == ["Alice Researcher", "Bob Researcher"]
    assert result["year"] == 2024
    assert {row["value"] for row in result["provenance"]["year"]["candidates"]} == {2023, 2024}


def test_first_submission_not_revision_is_preprint_year():
    text = ("A Reliable Scientific Study\nAlice Researcher\nUniversity of Example\n"
            "Originally submitted: October 12, 2023\nLast updated: July 18, 2024\n"
            "Abstract\nSource text.\narXiv:2310.08419v4 [cs.LG] 18 Jul 2024")
    result = extract_bibliography(document(text))
    assert result["year"] == 2023
    assert result["provenance"]["year"]["date_history"][0]["year"] == 2024


@pytest.mark.parametrize("header", [
    "Received: 2020\nAccepted: 2021", "Grant number: 2023001", "References: Smith (2022)",
    "We used the 2021 benchmark.", "Copyright-free data from 2020",
])
def test_ambiguous_or_nonpublication_year_stays_empty(header):
    text = "Title: A Reliable Scientific Study\n" + header + "\nAbstract\nSample text."
    result = extract_bibliography(document(text))
    assert result["year"] is None


def test_equal_priority_publication_year_conflict_is_reported():
    paper = extract_basic(document("Title: A Reliable Scientific Study\nYear: 2023\nYear: 2024\nAbstract\nText."))
    assert paper.year is None
    assert paper.extraction_meta["bibliographic"]["year"]["status"] == "conflict"
    assert any(row["code"] == "bibliographic_year_conflict" for row in paper.quality["issues"])


@pytest.mark.parametrize("line", ["Received: 2022; Published online: 2024", "Information Sciences 702 (2024) 121915"])
def test_publication_year_uses_its_own_marker_not_first_date(line):
    result = extract_bibliography(document(line + "\nTitle: A Reliable Scientific Study\nAbstract\nText."))
    assert result["year"] == 2024


def test_explicit_chinese_byline_superscripts_and_metadata_year():
    paper = extract_basic(document("论文标题：从原始文档构建可信知识系统\n作者：张三¹，李四2，王五*\n出版年份：2024\n摘要：原始文本。"))
    assert paper.title == "从原始文档构建可信知识系统"
    assert paper.authors == ["张三", "李四", "王五"]
    assert paper.year == 2024


def test_scalar_pseudonymous_authors_can_be_read_from_an_explicit_label():
    paper = extract_basic(document("Title: A Reliable Scientific Study\nAuthors: Alice, Bob\nAbstract\nText."))
    assert paper.authors == ["Alice", "Bob"]


def test_markdown_title_keeps_no_heading_marker():
    paper = extract_basic(document("# A Reliable Scientific Study\nAuthors: Alice, Bob\nYear: 2025\nAbstract\nText."), Path("study.md"))
    assert paper.title == "A Reliable Scientific Study"


def test_pdf_layout_reads_complete_title_and_multicolumn_author_grid(tmp_path):
    pymupdf = pytest.importorskip("pymupdf")
    path = tmp_path / "layout.pdf"
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text((70, 30), "Published as a conference paper at ICLR 2024", fontsize=10)
    page.insert_text((70, 90), "A Reliable Scientific Study", fontsize=18)
    page.insert_text((70, 113), "of Traceable Knowledge Systems", fontsize=18)
    for x, name in [(70, "Alice Researcher1"), (310, "Bob Researcher2")]:
        page.insert_text((x, 150), name, fontsize=12)
        page.insert_text((x, 166), "University of Example", fontsize=10)
    page.insert_text((70, 200), "ABSTRACT", fontsize=12)
    page.insert_text((70, 224), "This paper preserves explicit source evidence.", fontsize=10)
    page.insert_text((25, 550), "arXiv:2301.12345v2 [cs.CL] 20 Mar 2024", fontsize=20, rotate=90)
    pdf.set_metadata({"author": "Adobe Acrobat", "title": "Unreliable Creator Metadata", "creationDate": "D:20260101"})
    pdf.save(path)
    pdf.close()
    paper = extract_basic(parse_file(path), path)
    assert paper.title == "A Reliable Scientific Study of Traceable Knowledge Systems"
    assert paper.authors == ["Alice Researcher", "Bob Researcher"]
    assert paper.year == 2024
    assert paper.extraction_meta["bibliographic"]["title"]["rule"] == "pdf_title_layout"


def test_local_header_cannot_overwrite_good_byline_or_use_reference_names():
    source = document("Title: A Reliable Scientific Study\nAlice Researcher\nAbstract\nReferences: Reference Writer")
    base = StructuredPaper("A Reliable Scientific Study", authors=["Alice Researcher"], keywords=["source"])
    _apply_header_metadata(base, source, {"title": "Wrong Generated Title", "authors": ["Reference Writer"], "keywords": ["invented"]})
    assert base.title == "A Reliable Scientific Study" and base.authors == ["Alice Researcher"]
    assert base.keywords == ["source"]
    blank = StructuredPaper("Untitled Paper")
    _apply_header_metadata(blank, source, {"authors": ["Reference Writer"]})
    assert blank.authors == []
