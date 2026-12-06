"""Source bylines and section-aware extraction use the normal offline/LLM paths."""
import json
import pytest

from researchwiki.extraction.bibliography import extract_bibliography
from researchwiki.extraction.paper import document_chunks, extract_paper
from researchwiki.extraction.prompts import section_roles
from researchwiki.models import Page, ParsedDocument


@pytest.mark.parametrize(("byline", "affiliation", "names"), [
    ("I. Smith,1,2 Mei Li,2 Jo Müller3", "1University of Example, Hong Kong SAR",
     ["I. Smith", "Mei Li", "Jo Müller"]),
    ("Lina Ma1∗and Juan Ruiz2 and Paul R¨ottger3⋆", "2 Platform and Content Group, Example",
     ["Lina Ma", "Juan Ruiz", "Paul Röttger"]),
    ("John Kim, Senior Member, IEEE, and H. Xu", "CVPR Lab, Example",
     ["John Kim", "H. Xu"]),
    ("胡   泽\n①     许桐午\n①    杨宏宇", "①(某某大学计算机学院)",
     ["胡泽", "许桐午", "杨宏宇"]),
])
def test_byline_precision_recall_and_unchanged_quote(byline, affiliation, names):
    text = f"Title: A Paper With A Complex Byline\n{byline}\n{affiliation}\nAbstract\nSummary."
    result = extract_bibliography(ParsedDocument(text, [Page(1, text)]))
    assert result["authors"] == names
    source = result["provenance"]["authors"]
    assert source["confidence"] == "medium" and source["evidence"]
    assert all(text[item["char_start"]:item["char_end"]] == item["quote"] for item in source["evidence"])
    assert all(affiliation not in item["quote"] for item in source["evidence"])


def test_pdf_layout_excludes_other_column_heading_and_same_row_affiliation(tmp_path):
    pymupdf = pytest.importorskip("pymupdf")
    path = tmp_path / "layout.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((50, 48), "A Shared Method For Testing", fontsize=18)
        page.insert_text((50, 88), "John Example", fontsize=11)
        page.insert_text((240, 87), "Mary Scholar", fontsize=11)
        page.insert_text((50, 105), "AI Lab, Example", fontsize=11)
        page.insert_text((50, 125), "Abstract", fontsize=11)
        page.insert_text((350, 124), "I. INTRODUCTION", fontsize=11)
        text = page.get_text()
        pdf.save(path)
    result = extract_bibliography(ParsedDocument(text, [Page(1, text)]), path)
    assert result["authors"] == ["John Example", "Mary Scholar"]


def test_institution_after_byline_and_institution_only_label():
    def names(label):
        text = f"Title: A Study on Graphs\nAuthors: {label}\nAbstract\nA summary."
        return extract_bibliography(ParsedDocument(text, [Page(1, text)]))["authors"]

    assert names("Lina Liu, Wei Chen, Example University, Hong Kong SAR") == ["Lina Liu", "Wei Chen"]
    assert names("Example University, Athens") == []


def test_section_roles_keep_parent_attribution_and_unknown_fallback():
    headings = ["2 Related Work", "2.1 Prior Architecture", "3 方法", "3.1 Message Passing",
                "4 Experiments", "4.1 Metrics", "Appendix A", "References", "Unnumbered text"]
    roles = section_roles(headings)
    assert [roles[h] for h in headings] == [
        "related", "related", "method", "method", "experiment", "experiment", "appendix", "references", "unclassified"]


def test_mixed_section_guidance_preserves_complete_source_and_keeps_policy_checkpoints(tmp_path):
    from researchwiki.config import load_config

    class Client:
        enabled = True
        model = "section-test"
        provider = "fixture"
        def __init__(self):
            self.calls = []

        def structured(self, system, user):
            self.calls.append((system, user))
            return {"title": "A Source-Grounded Method", "methods": [{"name": "Simple Model"}]}

    text = ("A Source-Grounded Method\n\n2 Related Work\nA previous paper introduced PriorNet.\n\n"
            "3 Methodology\nWe train Simple Model with a weighted objective.\n\n"
            "3.1 Stage Two\nWe classify the pooled representations.\n\n"
            "4 Experiments\nPriorNet is included as a baseline.")
    doc = ParsedDocument(text, [Page(1, text)])
    client = Client()
    chunks = document_chunks(doc)
    assert load_config(tmp_path).ingestion["section_aware_extraction"] is False
    extract_paper(doc, client, checkpoint_dir=tmp_path)
    original, _ = client.calls[0]
    assert "SECTION READING GUIDE" not in original and "For method details use definition" not in original
    (tmp_path / "config.yaml").write_text("ingestion:\n  section_aware_extraction: true\n", encoding="utf-8")
    options = load_config(tmp_path).ingestion
    extract_paper(doc, client, checkpoint_dir=tmp_path, options=options)
    assert len(chunks) == 1 and len(client.calls) == 2
    system, user = client.calls[-1]
    assert chunks[0].text in user
    assert "overview / related / method / method / experiment" in system
    assert "training objective" in system and "workflow" in system and "Unclassified" in system
    extract_paper(doc, client, checkpoint_dir=tmp_path, options=options)
    extract_paper(doc, client, checkpoint_dir=tmp_path, options={"section_aware_extraction": False})
    assert len(client.calls) == 2
    identities = [json.loads(p.read_text())["identity"] for p in tmp_path.glob("extraction_*.json")]
    assert len({row["system_prompt_hash"] for row in identities}) == 2
    assert len({row["chunk_id"] for row in identities}) == 1
