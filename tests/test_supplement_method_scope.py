"""An experiment table's Method column must not scope method supplementation."""
import pytest

from researchwiki.extraction.paper import _focused_chunks, document_chunks
from researchwiki.models import Page, ParsedDocument


@pytest.mark.parametrize("table_header", [
    "Method\nClass\nAcc.\nF1",
    "Method\n\nPrecision\n\nRecall",
    "Method | Accuracy | F1",
    "Method\nAcc.\nN\nF\nT\nU",
])
def test_only_table_method_label_keeps_complete_original_ranges(table_header):
    pages = [Page(1, "Study\n\n1 Core Algorithm\nThe network updates every representation."),
             Page(2, "Results\n\nTable 1: Benchmark\n\n" + table_header + "\n\nAlpha 0.87"),
             Page(3, "Remaining discussion.")]
    doc = ParsedDocument("\n\n".join(p.text for p in pages), pages)
    planned = document_chunks(doc)
    selected, scoped = _focused_chunks(doc, planned, "method")
    assert not scoped and selected is planned
    assert sum(s["char_end"] - s["char_start"] for c in selected for s in c.segments) == sum(len(p.text) for p in pages)


def test_repeated_method_label_preserves_reliable_prose_section_only():
    pages = [Page(1, "Abstract\n\nMethod\nThe encoder creates continuous representations."),
             Page(2, "Experiments\n\nTable 2: Results\n\nMethod\nClass\nAcc.\n\nBaseline 0.64"),
             Page(3, "More result rows.\n\nMethod\nThe decoder generates a distribution.")]
    doc = ParsedDocument("\n\n".join(p.text for p in pages), pages)
    selected, scoped = _focused_chunks(doc, document_chunks(doc), "method")
    text = "".join(c.text for c in selected)
    assert scoped
    assert "The encoder creates" in text and "The decoder generates" in text
    assert "Baseline 0.64" not in text and "More result rows." not in text
