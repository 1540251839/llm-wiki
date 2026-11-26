from researchwiki.qa.windows import sentence_window
from researchwiki.index.database import _source_terms


def test_overlong_parent_preserves_platform_time_and_decimal_in_one_sentence():
    sentence = "At 12 hours the model achieves 83.9% for Twitter and 89.0% for Weibo."
    text = "Earlier background. " * 150 + sentence + " Next experiment. " * 100
    start = text.index("89.0")
    a,b = sentence_window(text,start,start+4,512)
    assert sentence in text[a:b] and b-a <= 512
    assert text[a:b].strip().endswith(".")


def test_technical_terms_and_peripheral_punctuation():
    for suffix in ("", "？", " ?  "):
        query, terms = _source_terms("Bi-GCN C++ F1-score"+suffix)
        assert query == "Bi-GCN C++ F1-score"
        assert {"bi-gcn","c++","f1-score"} <= set(terms)
