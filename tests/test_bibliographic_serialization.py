import pytest

from researchwiki.models import StructuredPaper


@pytest.mark.parametrize(
    "value",
    [None, "Alice; Bob", "王小明", {"name": "Alice"}, ("Alice", "Bob"), 2024, True],
)
def test_authors_reject_non_json_arrays(value):
    paper = StructuredPaper.from_dict({"title": "Study", "authors": value})
    assert paper.authors == []


def test_author_arrays_keep_only_nonempty_names_in_original_order():
    paper = StructuredPaper.from_dict({
        "title": "Study",
        "authors": [
            " Alice Smith ", "", "  ", None, True, 7, 3.5,
            {"name": "A University"}, ["Bob"], "王小明", "Alice Smith", "王小明 ", "Bob Jones",
        ],
    })
    assert paper.authors == ["Alice Smith", "王小明", "Bob Jones"]


@pytest.mark.parametrize("value", [1600, 2024, 2200, "1600", "2024", "2200", " 2024 "])
def test_year_accepts_valid_integer_or_four_ascii_digit_string(value):
    assert StructuredPaper.from_dict({"title": "Study", "year": value}).year == int(value)


@pytest.mark.parametrize(
    "value",
    [
        None, True, False, 2024.0, 2024.9, 1599, 2201, -2024, 0,
        "1599", "2201", "2024.0", "+2024", "-2024", "２０２４", "٢٠٢٤",
        "2e3", "02024", "24", "", "Year: 2024", "2024年", [2024], {"year": 2024},
    ],
)
def test_year_rejects_coercions_and_out_of_range_values(value):
    assert StructuredPaper.from_dict({"title": "Study", "year": value}).year is None


def test_bibliographic_round_trip_preserves_other_fields_and_source_metadata():
    original = StructuredPaper(
        title="论文原题", authors=["王小明", "Alice Smith"], year=2025,
        abstract="Original abstract", abstract_zh="中文摘要", source_path="raw/paper.pdf",
        source_hash="source-hash", extraction_mode="basic", research_problem="Research problem",
        extraction_meta={"metadata_source": "parser", "note": "do not alter"},
        quality={"warnings": ["manual verification"]},
        field_evidence=[{"field": "year", "page": 1, "quote": "Published 2025"}],
    )
    assert StructuredPaper.from_dict(original.to_dict()).to_dict() == original.to_dict()


def test_invalid_bibliography_does_not_modify_input_payload_or_source_metadata():
    data = {
        "title": "Study", "authors": {"name": "A University"}, "year": True,
        "source_hash": "original-hash", "extraction_meta": {"metadata_source": "model"},
    }
    paper = StructuredPaper.from_dict(data)
    assert paper.authors == [] and paper.year is None
    assert data["authors"] == {"name": "A University"} and data["year"] is True
    assert paper.source_hash == "original-hash"
    assert paper.extraction_meta == {"metadata_source": "model"}
