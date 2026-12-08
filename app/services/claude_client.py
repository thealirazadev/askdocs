"""Thin wrapper around the Anthropic SDK for answer composition.

The only place the anthropic package is imported. A single non-streaming messages.create call
per question; no second LLM provider, no streaming.

The SDK retries connection errors, 408, 409, 429, and 5xx responses with exponential backoff
and honours Retry-After; max_retries and the per-attempt timeout come from settings so a stuck
upstream cannot hold a worker thread for the SDK's ten-minute default. Every call logs its token
usage, stop reason, and latency (never the prompt or the answer) so cost can be tracked from the
JSON log.
"""

import logging
import time
from dataclasses import dataclass

import anthropic

from app.errors import (
    ModelApiError,
    ModelNotConfiguredError,
    ModelRateLimitedError,
    ModelTimeoutError,
)

logger = logging.getLogger("askdocs.model")

MAX_TOKENS = 1024
DEFAULT_TIMEOUT_SECONDS = 60.0
DEFAULT_MAX_RETRIES = 2

_OVERLOADED_STATUS = 529


@dataclass(frozen=True)
class Completion:
    """The model's text, and whether it stopped at max_tokens instead of finishing."""

    text: str
    truncated: bool = False


class ClaudeClient:
    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        max_tokens: int = MAX_TOKENS,
    ):
        self._configured = bool(api_key)
        self._client = anthropic.Anthropic(
            api_key=api_key, timeout=timeout, max_retries=max_retries
        )
        self._model = model
        self._max_tokens = max_tokens

    def complete(self, system: str, user_message: str) -> Completion:
        if not self._configured:
            raise ModelNotConfiguredError(
                "No model API key is configured. Set ANTHROPIC_API_KEY and restart the server."
            )
        start = time.monotonic()
        try:
            response = self._client.messages.create(
                model=self._model,
                max_tokens=self._max_tokens,
                system=system,
                messages=[{"role": "user", "content": user_message}],
            )
        except anthropic.APIError as exc:
            raise _translate(exc) from exc

        usage = getattr(response, "usage", None)
        stop_reason = getattr(response, "stop_reason", None)
        fields = {
            "model": self._model,
            "stop_reason": stop_reason,
            "input_tokens": getattr(usage, "input_tokens", None),
            "output_tokens": getattr(usage, "output_tokens", None),
            "duration_ms": round((time.monotonic() - start) * 1000, 2),
        }
        logger.info("model_call", extra=fields)
        truncated = stop_reason == "max_tokens"
        if truncated:
            logger.warning("model_output_truncated", extra=fields)
        text = "".join(
            block.text for block in response.content if getattr(block, "type", None) == "text"
        )
        return Completion(text=text, truncated=truncated)


def _translate(exc: anthropic.APIError) -> ModelApiError:
    """Map SDK errors (raised after the SDK's own retries) to stable API error codes."""
    if isinstance(exc, anthropic.APITimeoutError):
        logger.warning("model_call_failed", extra={"reason": "timeout"})
        return ModelTimeoutError("The model did not respond in time. Please try again.")
    status_code = getattr(exc, "status_code", None)
    if isinstance(exc, anthropic.RateLimitError) or status_code == _OVERLOADED_STATUS:
        logger.warning(
            "model_call_failed", extra={"reason": "busy", "upstream_status": status_code}
        )
        return ModelRateLimitedError(
            "The model is busy right now. Please try again shortly.",
            retry_after=_retry_after(exc),
        )
    logger.warning(
        "model_call_failed", extra={"reason": type(exc).__name__, "upstream_status": status_code}
    )
    return ModelApiError("The Claude API request failed. Please try again.")


def _retry_after(exc: anthropic.APIError) -> int | None:
    response = getattr(exc, "response", None)
    if response is None:
        return None
    raw = response.headers.get("retry-after")
    try:
        seconds = float(raw) if raw is not None else None
    except ValueError:
        return None
    if seconds is None or seconds < 0:
        return None
    return max(1, round(seconds))
