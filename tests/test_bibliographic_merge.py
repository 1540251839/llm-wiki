"""Bibliographic fields cannot be assembled from full-text model guesses."""
import copy
from pathlib import Path

import pytest

import researchwiki.extraction.paper as extraction
from researchwiki.models import EntityMention, Page, ParsedDocument, StructuredPaper


class BibliographicModel:
    enabled = True
    provider = "test"
    model = "bibliographic-unit-test"

    def __init__(self):
        self.users = []

    def structured(self, _system, user):
        self.users.append(user)
        return {"title": "An Evidence Study", "authors": ["A Reference Author"], "year": 1999,
                "methodology": "研究保留原文证据。", "methods": [{"name": "Source Reader"}]}


def source():
    text = ("Title: An Evidence Study\nAuthors: Alice Researcher, Bob Researcher\n"
            "Published: 2025\n\nAbstract\n"
            "A source reader retains complete original text with evidence.\n\n"
            "1 Introduction\n" + "Original source content. " * 120)
    return ParsedDocument(text, [Page(1, text)])


def bibliography(authors=None, year=2025):
    return {
        "title": "An Evidence Study", "authors": ["Alice Researcher", "Bob Researcher"] if authors is None else authors,
        "year": year, "provenance": {"version": "test-bibliography-1",
            "authors": {"source": "visible_byline", "quote": "Alice Researcher, Bob Researcher"},
            "year": {"source": "publication_label", "quote": "Published: 2025"}},
    }


def use_offline(monkeypatch, value):
    calls = []

    def offline(document, source_path=None):
        calls.append((document, source_path))
        return copy.deepcopy(value)

    monkeypatch.setattr(extraction, "extract_bibliography", offline)
    return calls


def test_merge_uses_offline_bibliography_not_reference_byline_or_first_year(monkeypatch):
    document = source()
    offline = bibliography()
    saved = copy.deepcopy(offline)
    use_offline(monkeypatch, offline)
    chunks = extraction.document_chunks(document, 1000)
    local = [StructuredPaper("An Evidence Study", authors=["A Reference Author"], year=1999,
                             methods=[EntityMention("Source Reader")]) for _ in chunks]
    local[0].authors, local[0].year = ["Alice Researcher", "Bob Researcher"], 2025
    result = extraction._merge(local, chunks, BibliographicModel(), document, 1000)
    assert result.authors == offline["authors"] and result.year == 2025
    assert result.extraction_meta["year_candidates"] == [2025, 1999]
    assert result.extraction_meta["author_candidates"] == ["Alice Researcher", "Bob Researcher", "A Reference Author"]
    assert result.extraction_meta["bibliographic_conflicts"] == {"authors": [["A Reference Author"]], "year": [1999]}
    assert result.extraction_meta["bibliographic"] == saved["provenance"]
    assert result.extraction_meta["bibliographic_candidates"][0]["chunk_id"] == chunks[0].chunk_id
    assert offline == saved
    # Reordering guesses cannot change the selected author order or year.
    reversed_result = extraction._merge(list(reversed(local)), list(reversed(chunks)), BibliographicModel(), document, 1000)
    assert reversed_result.authors == result.authors and reversed_result.year == result.year


def test_no_offline_bibliography_leaves_guesses_unpublished(monkeypatch):
    use_offline(monkeypatch, bibliography(authors=[], year=None))
    result = extraction.extract_paper(source(), BibliographicModel())
    assert result.authors == [] and result.year is None
    assert result.extraction_meta["author_candidates"] == ["A Reference Author"]
    assert result.extraction_meta["year_candidates"] == [1999]
    assert result.extraction_meta["bibliographic_conflicts"] == {}


def test_enrich_preserves_baseline_bibliography_and_provenance(monkeypatch):
    use_offline(monkeypatch, bibliography())
    baseline = StructuredPaper("An Evidence Study", authors=["Trusted Original Author"], year=2024,
                               abstract="Original source abstract.", extraction_mode="basic")
    baseline.extraction_meta = {"bibliographic": {
        "authors": {"source": "trusted_header", "quote": "Trusted Original Author"},
        "year": {"source": "trusted_publication_date", "quote": "2024"}}}
    saved = copy.deepcopy(baseline)
    result = extraction.enrich_paper(source(), baseline, BibliographicModel())
    assert result.authors == saved.authors and result.year == saved.year
    assert result.extraction_meta["bibliographic"]["authors"] == saved.extraction_meta["bibliographic"]["authors"]
    assert result.extraction_meta["bibliographic"]["year"] == saved.extraction_meta["bibliographic"]["year"]
    assert result.extraction_meta["bibliographic_conflicts"] == {"authors": [["A Reference Author"]], "year": [1999]}
    assert baseline == saved


def test_enrich_missing_metadata_uses_offline_source_path(monkeypatch):
    calls = use_offline(monkeypatch, bibliography())
    baseline = StructuredPaper("An Evidence Study", abstract="Original source abstract.", extraction_mode="basic")
    document = source()
    result = extraction.enrich_paper(document, baseline, BibliographicModel(), source_path=Path("paper.pdf"))
    assert result.authors == ["Alice Researcher", "Bob Researcher"] and result.year == 2025
    assert calls[-1] == (document, Path("paper.pdf"))
    assert baseline.authors == [] and baseline.year is None


def test_post_merge_metadata_correction_keeps_completed_chunk_checkpoints(monkeypatch, tmp_path):
    offline = bibliography()
    use_offline(monkeypatch, offline)
    document = source()
    before_source = copy.deepcopy(document)
    original_model = BibliographicModel()
    first = extraction.extract_paper(document, original_model, checkpoint_dir=tmp_path,
                                     options={"max_chunk_chars": 1000})
    chunk_ids = [value.chunk_id for value in extraction.document_chunks(document, 1000)]
    checkpoint_bytes = {path.name: path.read_bytes() for path in tmp_path.glob("extraction_*.json")}
    assert len(original_model.users) == len(chunk_ids)
    offline["authors"], offline["year"] = ["Corrected Original Author"], 2026
    cached_model = BibliographicModel()
    second = extraction.extract_paper(document, cached_model, checkpoint_dir=tmp_path,
                                      options={"max_chunk_chars": 1000})
    assert cached_model.users == []
    assert second.extraction_meta["cached_chunk_count"] == len(chunk_ids)
    assert second.authors == ["Corrected Original Author"] and second.year == 2026
    assert first.authors == ["Alice Researcher", "Bob Researcher"] and first.year == 2025
    assert {path.name: path.read_bytes() for path in tmp_path.glob("extraction_*.json")} == checkpoint_bytes
    assert [value.chunk_id for value in extraction.document_chunks(document, 1000)] == chunk_ids
    assert document.text == before_source.text and document.pages == before_source.pages


@pytest.mark.parametrize("focus", ["method", "experiment", "overview"])
def test_supplement_does_not_replace_bibliographic_fields_or_provenance(monkeypatch, focus):
    use_offline(monkeypatch, bibliography())
    baseline = StructuredPaper("An Evidence Study", authors=["Trusted Original Author"], year=2024,
                               abstract="Original source abstract.", extraction_mode="basic")
    baseline.extraction_meta = {"bibliographic": {"authors": {"source": "trusted_header"},
                                                 "year": {"source": "trusted_publication_date"}}}
    saved = copy.deepcopy(baseline)
    result = extraction.supplement_paper(source(), baseline, BibliographicModel(), focus)
    assert result.title == saved.title and result.authors == saved.authors and result.year == saved.year
    assert result.extraction_meta["bibliographic"] == saved.extraction_meta["bibliographic"]
    assert baseline == saved
