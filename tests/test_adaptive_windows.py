from researchwiki.qa.windows import sentence_window
from researchwiki.index.database import _source_terms


def test_overlong_parent_preserves_platform_time_and_decimal_in_one_sentence():
    sentence = "At 12 hours the model achieves 83.9% for Twitter and 89.0% for Weibo."
    text = "Earlier background. " * 150 + sentence + " Next experiment. " * 100
    start = text.index("89.0")
    a, b = sentence_window(text, start, start + 4, 512)
    assert sentence in text[a:b] and b - a <= 512
    assert text[a:b].strip().endswith(".")


def test_technical_terms_and_peripheral_punctuation():
    for suffix in ("", "？", " ?  "):
        query, terms = _source_terms("Bi-GCN C++ F1-score" + suffix)
        assert query == "Bi-GCN C++ F1-score"
        assert {"bi-gcn", "c++", "f1-score"} <= set(terms)


def test_actual_sqlite_fallback_and_literal_technical_symbols(tmp_path):
    from researchwiki.app import ingest
    from researchwiki.config import load_config
    from researchwiki.index.database import Database

    config = load_config(tmp_path)
    for name, text in [
        ("precise", "该研究分析传播网络和谣言。Bi-GCN uses C++ for F1-score."),
        ("distractor", "C and Bi GCN use separate tokens for F1 score."),
    ]:
        path = tmp_path / (name + ".md")
        path.write_text("# " + name + "\n\n" + text)
        ingest(config, path, quality_mode="basic")
    db = Database(config.db_path)
    try:
        for fts in (db.source_fts_available, False):
            db.source_fts_available = fts
            for question in ["C++", "Bi-GCN", "F1-score", "传播网络"]:
                plain = db.search_source_chunks(question)
                punctuated = db.search_source_chunks(question + "？")
                assert plain and {r["source_id"] for r in plain} == {
                    r["source_id"] for r in punctuated
                }
                assert all(question in r["content"] for r in plain)
            if not fts:
                assert db.search_source_chunks("如何分析传播网络？")
    finally:
        db.close()
