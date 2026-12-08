import json
import logging

import anthropic
import httpx
import pytest

from app.errors import (
    ModelApiError,
    ModelNotConfiguredError,
    ModelRateLimitedError,
    ModelTimeoutError,
)
from app.services.claude_client import MAX_TOKENS, ClaudeClient, Completion


def client_with(handler) -> ClaudeClient:
    client = ClaudeClient("test-key", "claude-opus-5-5")
    client._client = anthropic.Anthropic(
        api_key="test-key",
        max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    return client


def test_complete_sends_one_request_and_joins_text_blocks():
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-opus-5-5",
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": "Thirty "}, {"type": "text", "text": "days."}],
                "usage": {"input_tokens": 10, "output_tokens": 3},
            },
        )

    assert client_with(handler).complete("system", "question") == Completion("Thirty days.")
    assert sent[0]["model"] == "claude-opus-5-5"
    assert sent[0]["max_tokens"] == MAX_TOKENS
    assert sent[0]["system"] == "system"


def test_api_errors_become_a_friendly_model_error():
    def handler(request):
        return httpx.Response(500, json={"type": "error", "error": {"type": "api_error"}})

    with pytest.raises(ModelApiError):
        client_with(handler).complete("system", "question")


def _message(stop_reason="end_turn", text="Answer."):
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "stop_reason": stop_reason,
        "content": [{"type": "text", "text": text}],
        "usage": {"input_tokens": 120, "output_tokens": 7},
    }


def test_timeout_retries_and_max_tokens_come_from_the_constructor():
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=_message())

    client = ClaudeClient("test-key", "claude-opus-5-5", timeout=12.5, max_retries=4, max_tokens=99)
    assert client._client.timeout == 12.5
    assert client._client.max_retries == 4

    client._client = client._client.with_options(
        http_client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    client.complete("system", "question")
    assert sent[0]["max_tokens"] == 99


def test_missing_api_key_fails_fast_without_a_request():
    sent = []

    def handler(request):
        sent.append(request)
        return httpx.Response(200, json=_message())

    client = ClaudeClient("", "claude-opus-5-5")
    client._client = anthropic.Anthropic(
        api_key="unused", http_client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    with pytest.raises(ModelNotConfiguredError) as raised:
        client.complete("system", "question")
    assert raised.value.status_code == 503
    assert raised.value.code == "model_not_configured"
    assert sent == []


def test_rate_limit_maps_to_503_with_retry_after():
    def handler(request):
        return httpx.Response(
            429,
            headers={"retry-after": "7"},
            json={"type": "error", "error": {"type": "rate_limit_error", "message": "slow"}},
        )

    with pytest.raises(ModelRateLimitedError) as raised:
        client_with(handler).complete("system", "question")
    assert raised.value.status_code == 503
    assert raised.value.headers == {"Retry-After": "7"}


def test_overloaded_maps_to_rate_limited_without_retry_after():
    def handler(request):
        return httpx.Response(
            529, json={"type": "error", "error": {"type": "overloaded_error", "message": "busy"}}
        )

    with pytest.raises(ModelRateLimitedError) as raised:
        client_with(handler).complete("system", "question")
    assert raised.value.headers is None


def test_unparseable_retry_after_is_dropped():
    def handler(request):
        return httpx.Response(
            429,
            headers={"retry-after": "Wed, 21 Oct 2015 07:28:00 GMT"},
            json={"type": "error", "error": {"type": "rate_limit_error", "message": "slow"}},
        )

    with pytest.raises(ModelRateLimitedError) as raised:
        client_with(handler).complete("system", "question")
    assert raised.value.headers is None


def test_timeouts_map_to_504():
    def handler(request):
        raise httpx.ReadTimeout("timed out", request=request)

    with pytest.raises(ModelTimeoutError) as raised:
        client_with(handler).complete("system", "question")
    assert raised.value.status_code == 504
    assert raised.value.code == "model_timeout"


def test_transient_errors_are_retried_by_the_sdk():
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(
                500,
                headers={"retry-after-ms": "10"},
                json={"type": "error", "error": {"type": "api_error", "message": "oops"}},
            )
        return httpx.Response(200, json=_message())

    client = client_with(handler)
    client._client = client._client.with_options(max_retries=1)
    assert client.complete("system", "question").text == "Answer."
    assert len(calls) == 2


def test_usage_is_logged_without_prompt_or_answer(caplog):
    def handler(request):
        return httpx.Response(200, json=_message(text="Secret answer."))

    with caplog.at_level(logging.INFO, logger="askdocs.model"):
        client_with(handler).complete("system", "secret question")

    (record,) = [r for r in caplog.records if r.getMessage() == "model_call"]
    assert record.input_tokens == 120
    assert record.output_tokens == 7
    assert record.stop_reason == "end_turn"
    assert record.model == "claude-opus-5-5"
    assert record.duration_ms >= 0
    logged = " ".join(str(v) for r in caplog.records for v in vars(r).values())
    assert "secret question" not in logged
    assert "Secret answer." not in logged


def test_truncated_output_is_flagged(caplog):
    def handler(request):
        return httpx.Response(200, json=_message(stop_reason="max_tokens"))

    with caplog.at_level(logging.INFO, logger="askdocs.model"):
        completion = client_with(handler).complete("system", "question")

    assert completion.truncated is True
    assert "model_output_truncated" in [r.getMessage() for r in caplog.records]
