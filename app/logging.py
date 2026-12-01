"""Structured JSON logging and a request-id middleware.

Emits one JSON object per line: timestamp, level, logger, message, the current request_id when
inside a request, plus any contextual fields passed via the stdlib logging `extra` dict. Never
log document text, question bodies, or secrets (ANTHROPIC_API_KEY, API_KEY) - callers must not
pass those as extra fields.
"""

import json
import logging
import re
import sys
import time
import uuid
from contextvars import ContextVar

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# The id of the request being handled, or None outside a request (startup, shutdown).
request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

_REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,128}")

# color_message: uvicorn's ANSI-coloured copy of the message, noise in JSON logs.
_RESERVED = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {
    "message",
    "asctime",
    "color_message",
}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        request_id = request_id_var.get()
        if request_id is not None:
            payload["request_id"] = request_id
        for key, value in record.__dict__.items():
            if key not in _RESERVED:
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    root.handlers.clear()
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    root.setLevel(level.upper())
    # uvicorn installs its own plain-text handlers; send its messages through the JSON
    # handler instead. Its access log duplicates RequestIdMiddleware's request_handled line.
    for name in ("uvicorn", "uvicorn.error"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True
    access = logging.getLogger("uvicorn.access")
    access.handlers.clear()
    access.propagate = False
    access.disabled = True


class RequestIdMiddleware:
    """Assigns a per-request id, makes it visible to every log line, and echoes it in the response.

    A pure ASGI middleware rather than BaseHTTPMiddleware: an unhandled exception still gets an
    X-Request-ID header and a request_handled line, where BaseHTTPMiddleware let the exception
    escape to Starlette's outermost error handler and both were lost on exactly the responses that
    most need correlating. The id is held in a context variable, so logs emitted inside the
    request, including from worker threads, carry it.

    A client-supplied X-Request-ID is reused only if it is 1 to 128 characters of
    [A-Za-z0-9._-]; anything else is replaced, so a caller cannot push arbitrary text into the
    logs or have an oversized header echoed back.
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _accept_request_id(Headers(scope=scope).get("x-request-id"))
        scope.setdefault("state", {})["request_id"] = request_id
        token = request_id_var.set(request_id)
        start = time.monotonic()
        status_code = 500
        response_started = False

        async def send_with_id(message: Message) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status_code = message["status"]
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        except Exception:
            logging.getLogger("askdocs").exception(
                "unhandled_error", extra={"route": scope.get("path", "")}
            )
            if response_started:
                raise
            status_code = 500
            response = JSONResponse(
                status_code=500,
                content={
                    "error": {"code": "internal_error", "message": "An unexpected error occurred."}
                },
                headers={"X-Request-ID": request_id},
            )
            await response(scope, receive, send)
        finally:
            logging.getLogger("askdocs.request").info(
                "request_handled",
                extra={
                    "route": scope.get("path", ""),
                    "method": scope.get("method", ""),
                    "status_code": status_code,
                    "duration_ms": round((time.monotonic() - start) * 1000, 2),
                },
            )
            request_id_var.reset(token)


def _accept_request_id(raw: str | None) -> str:
    if raw and _REQUEST_ID_PATTERN.fullmatch(raw):
        return raw
    return uuid.uuid4().hex
