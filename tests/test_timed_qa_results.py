import pytest

from researchwiki.qa.excerpts import raw_sentences
from researchwiki.qa.verification import statement_support


ORIGINAL = ("Several baselines were evaluated.\nPar-\nticularly, Encoder-2 reached "
            "82.8% accuracy for Twitter and 91.0% for Weibo within 12 hours.")


def test_wrapped_sentence_used_for_attribution_retains_its_full_source_slice():
    assert list(raw_sentences(ORIGINAL))[-1] == ORIGINAL.split("evaluated.\n", 1)[1]


@pytest.mark.parametrize("score,model,platform,deadline,valid", [
    ("91.0%", "Encoder-2", "Weibo", "12 小时内", True),
    ("82.8%", "Encoder-2", "Weibo", "12 小时内", False),
    ("91.0%", "Encoder-3", "Weibo", "12 小时内", False),
    ("91.0%", "Encoder-2", "Twitter", "12 小时内", False),
    ("91.0%", "Encoder-2", "Weibo", "24 小时内", False),
    ("91.0%", "Encoder-2", "Weibo", "", False),
])
def test_metric_is_bound_to_model_platform_and_deadline(score, model, platform, deadline, valid):
    text = f"{model} 在 {platform} 上{deadline}的准确率为 {score}。"
    status, numeric, _ = statement_support(text, [ORIGINAL])
    assert (numeric == "matched") is valid
    assert (status in {"partial", "supported"}) is valid
