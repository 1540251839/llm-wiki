from researchwiki.graph.experiment_export import export_comparison


def test_export_escapes_untrusted_text_and_marks_missing_records():
    result = {
        "papers": [{"source_id": "source", "title": "=SUM(1,2) & 50% #a_b", "records": []}],
        "selected": {"source": None}, "comparisons": [],
    }
    csv, _, _ = export_comparison(result, "csv")
    assert "'=SUM(1,2) & 50% #a_b" in csv and "unavailable" in csv
    latex, _, _ = export_comparison(result, "latex")
    assert r"\& 50\% \#a\_b" in latex
    assert "source_id=source" in latex and "Not reported" in latex
