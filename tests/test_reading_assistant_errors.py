"""Reading assistant output budget and privacy-safe diagnostics."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from researchwiki.llm.client import LLMClient, StructuredOutputError
from researchwiki.web.reader_tools import assist_text


def config(limit=8192):
    return SimpleNamespace(llm={"provider": "deepseek", "model": "fixture",
                                "api_key": "fixture", "max_output_tokens": limit})


def failure(reason, **event):
    return StructuredOutputError("SECRET_PROVIDER_PAYLOAD", reason=reason, retryable=True,
                                 metadata={"events": [event]})


def test_reading_retries_truncated_completion_with_larger_budget(monkeypatch):
    budgets = []
    def generate(self, system, user, *, max_output_tokens):
        budgets.append(max_output_tokens)
        if len(budgets) == 1:
            raise failure("truncated", status="truncated")
        return "完整解释"
    monkeypatch.setattr(LLMClient, "generate", generate)
    result = assist_text(config(), "解释", {"选区": "original"})
    assert budgets == [4096, 8192]
    assert result["answer"] == "完整解释"
    assert result["kind"] == "interpretation"


def test_reading_respects_configured_limit(monkeypatch):
    budgets = []
    def generate(self, system, user, *, max_output_tokens):
        budgets.append(max_output_tokens)
        raise failure("truncated")
    monkeypatch.setattr(LLMClient, "generate", generate)
    with pytest.raises(HTTPException) as caught:
        assist_text(config(1800), "解释", {})
    assert budgets == [1800]
    assert "输出上限" in caught.value.detail
    assert "SECRET_PROVIDER_PAYLOAD" not in caught.value.detail


@pytest.mark.parametrize(("event", "message"), [
    ({"http_status": 401}, "认证失败"),
    ({"http_status": 402}, "额度不足"),
    ({"http_status": 429}, "HTTP 429"),
    ({"http_status": 404}, "接口拒绝请求"),
    ({"http_status": 503}, "服务暂时不可用"),
    ({"status": "timeout"}, "超时"),
    ({"status": "network_error"}, "无法连接"),
])
def test_reading_reports_safe_failure_category_without_extra_retry(monkeypatch, event, message):
    calls = []
    def generate(self, system, user, *, max_output_tokens):
        calls.append(max_output_tokens)
        raise failure("request_failed", **event)
    monkeypatch.setattr(LLMClient, "generate", generate)
    with pytest.raises(HTTPException) as caught:
        assist_text(config(), "解释", {})
    assert calls == [4096]
    assert caught.value.status_code == 502
    assert message in caught.value.detail
    assert "SECRET_PROVIDER_PAYLOAD" not in caught.value.detail
