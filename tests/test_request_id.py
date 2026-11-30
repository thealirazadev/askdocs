"""Request ids: validated, echoed on every response, and stamped on every log line."""

import io
import json
import logging
import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.errors import register_exception_handlers
from app.logging import JsonFormatter, RequestIdMiddleware
from tests.conftest import upload_text_file


@pytest.fixture
def json_logs():
    """Capture formatted JSON lines at emit time, while the request context is still active."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    previous_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.INFO)

    def lines():
        return [json.loads(line) for line in stream.getvalue().splitlines() if line]

    yield lines
    root.removeHandler(handler)
    root.setLevel(previous_level)


@pytest.fixture
def probe_client():
    app = FastAPI()
    app.add_middleware(RequestIdMiddleware)
    register_exception_handlers(app)

    @app.get("/sync")
    def sync_route():
        logging.getLogger("askdocs.test").info("inside_sync_route")
        return {"ok": True}

    @app.get("/boom")
    def boom():
        raise RuntimeError("something broke")

    return TestClient(app, raise_server_exceptions=False)


def _by_message(lines, message):
    return [line for line in lines if line["message"] == message]


def test_valid_client_id_is_echoed_and_logged(client, json_logs):
    resp = upload_text_file(client, "a.txt", "hello world", "text/plain")
    request_id = resp.headers["X-Request-ID"]
    resp = client.get("/documents", headers={"X-Request-ID": "trace-42.a_b"})

    assert resp.headers["X-Request-ID"] == "trace-42.a_b"
    (indexed,) = _by_message(json_logs(), "document_indexed")
    assert indexed["request_id"] == request_id
    handled = _by_message(json_logs(), "request_handled")
    assert [line["request_id"] for line in handled] == [request_id, "trace-42.a_b"]


@pytest.mark.parametrize("raw", ["x" * 129, "bad id", 'quote"d', "new\\nline", ""])
def test_unsafe_client_ids_are_replaced(probe_client, raw):
    resp = probe_client.get("/sync", headers={"X-Request-ID": raw})
    assert re.fullmatch(r"[0-9a-f]{32}", resp.headers["X-Request-ID"])


def test_logs_from_worker_threads_carry_the_request_id(probe_client, json_logs):
    resp = probe_client.get("/sync", headers={"X-Request-ID": "abc"})

    assert resp.status_code == 200
    (line,) = _by_message(json_logs(), "inside_sync_route")
    assert line["request_id"] == "abc"


def test_unhandled_errors_keep_the_request_id(probe_client, json_logs):
    resp = probe_client.get("/boom", headers={"X-Request-ID": "abc"})

    assert resp.status_code == 500
    assert resp.headers["X-Request-ID"] == "abc"
    assert resp.json() == {
        "error": {"code": "internal_error", "message": "An unexpected error occurred."}
    }
    assert "something broke" not in resp.text
    (error,) = _by_message(json_logs(), "unhandled_error")
    assert error["request_id"] == "abc"
    assert "RuntimeError: something broke" in error["exception"]
    (handled,) = _by_message(json_logs(), "request_handled")
    assert handled["status_code"] == 500
    assert handled["request_id"] == "abc"


def test_logs_outside_a_request_have_no_request_id(json_logs):
    logging.getLogger("askdocs.test").info("startup_line")
    (line,) = _by_message(json_logs(), "startup_line")
    assert "request_id" not in line
