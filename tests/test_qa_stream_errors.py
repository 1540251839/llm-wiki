import http.client
import io
import json
import urllib.error
from unittest.mock import patch

import pytest

from researchwiki.llm.client import LLMClient, StructuredOutputError


def frame(payload):
    return b"data: " + json.dumps(payload).encode() + b"\n\n"


def choice(content=None, finish=None, **delta):
    return frame({"choices": [{"delta": {"content": content, **delta}, "finish_reason": finish}]})


DONE = b"data: [DONE]\n\n"


@pytest.fixture
def client():
    return LLMClient({"api_key": "test-credential-only", "max_retries": 3, "max_output_tokens": 2048})


@pytest.mark.parametrize(("status", "reason"), [
    (401, "provider_auth"), (403, "provider_auth"), (402, "provider_billing"),
    (429, "provider_rate_limit"), (400, "provider_configuration"), (404, "provider_configuration"),
    (422, "provider_configuration"), (408, "provider_timeout"), (504, "provider_timeout"),
    (503, "provider_unavailable"),
])
def test_provider_http_errors_are_classified_without_echoing_inputs(client, status, reason):
    error = urllib.error.HTTPError("https://example.invalid", status, "private-provider-message", {},
                                   io.BytesIO(b"private-provider-body"))
    with patch("urllib.request.urlopen", side_effect=error) as request:
        with pytest.raises(StructuredOutputError) as caught:
            list(client.stream_generate("private-system-message", "private-user-message"))
    assert request.call_count == 1
    assert caught.value.reason == reason
    assert caught.value.metadata == {"http_status": status}
    assert "private" not in str(caught.value)
    assert client.api_key not in str(caught.value)


@pytest.mark.parametrize(("suffix", "reason"), [
    (choice(finish="length") + DONE, "truncated"),
    (choice(finish="content_filter") + DONE, "content_filtered"),
    (choice(finish="aborted") + DONE, "incomplete_response"),
    (choice(finish="stop"), "stream_disconnected"),
    (b"data: {bad\n", "invalid_response"),
    (frame({"choices": ["unexpected"]}), "invalid_response"),
    (frame({"error": {"message": "private-provider-message"}}), "provider_unavailable"),
])
def test_stream_failures_after_content_must_invalidate_the_answer(client, suffix, reason):
    with patch("urllib.request.urlopen", return_value=io.BytesIO(choice("partial [1]") + suffix)) as request:
        stream = client.stream_generate("system", "question")
        assert next(stream) == "partial [1]"
        with pytest.raises(StructuredOutputError) as caught:
            list(stream)
    assert request.call_count == 1
    assert caught.value.reason == reason
    assert "private" not in str(caught.value)


@pytest.mark.parametrize(("error", "reason"), [
    (urllib.error.URLError(TimeoutError()), "provider_timeout"),
    (TimeoutError(), "provider_timeout"),
    (http.client.IncompleteRead(b"partial", 44), "stream_disconnected"),
])
def test_transport_errors_do_not_trigger_a_second_request(client, error, reason):
    with patch("urllib.request.urlopen", side_effect=error) as request:
        with pytest.raises(StructuredOutputError) as caught:
            list(client.stream_generate("system", "question"))
    assert request.call_count == 1
    assert caught.value.reason == reason


def test_only_answer_content_is_emitted_and_configured_budget_is_sent(client):
    reasoning = choice(reasoning_content="private-reasoning")
    with patch("urllib.request.urlopen", return_value=io.BytesIO(reasoning + choice("ok", "stop") + DONE)) as request:
        assert list(client.stream_generate("system", "question")) == ["ok"]
        assert json.loads(request.call_args.args[0].data)["max_tokens"] == 2048
    with patch("urllib.request.urlopen", return_value=io.BytesIO(reasoning + DONE)):
        with pytest.raises(StructuredOutputError) as caught:
            list(client.stream_generate("system", "question"))
    assert caught.value.reason == "empty"
