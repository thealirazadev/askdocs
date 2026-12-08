"""An oversized upload body is refused before the server reads it."""

import asyncio
import json

from app.body_limit import UploadBodyLimitMiddleware
from app.main import app as askdocs_app

CHUNK = 1024 * 1024
MAX_UPLOAD_BODY_BYTES = next(
    m.kwargs["max_body_bytes"]
    for m in askdocs_app.user_middleware
    if m.cls is UploadBodyLimitMiddleware
)
PART_HEADER = (
    b'--x\r\nContent-Disposition: form-data; name="file"; filename="big.txt"\r\n'
    b"Content-Type: text/plain\r\n\r\n"
)


def _post_documents(app, total_bytes: int, *, with_length: bool) -> tuple[int, dict, int]:
    """Send a multipart POST /documents of total_bytes; return status, body and chunks read."""
    headers = [(b"content-type", b"multipart/form-data; boundary=x")]
    if with_length:
        headers.append((b"content-length", str(total_bytes).encode()))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/documents",
        "raw_path": b"/documents",
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "client": ("127.0.0.1", 1234),
        "server": ("testserver", 80),
    }
    remaining = total_bytes
    reads = 0
    sent: list[dict] = []

    async def receive():
        nonlocal remaining, reads
        if remaining <= 0:
            return {"type": "http.disconnect"}
        size = min(CHUNK, remaining)
        chunk = (PART_HEADER + b"a" * size)[:size] if reads == 0 else b"a" * size
        reads += 1
        remaining -= size
        return {"type": "http.request", "body": chunk, "more_body": remaining > 0}

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return status, json.loads(body), reads


def test_declared_oversized_body_is_refused_unread(client):
    status, body, reads = _post_documents(client.app, MAX_UPLOAD_BODY_BYTES + 1, with_length=True)

    assert status == 413
    assert body["error"]["code"] == "file_too_large"
    assert "upload limit" in body["error"]["message"]
    assert reads == 0


def test_streamed_oversized_body_stops_at_the_limit(client):
    # No Content-Length, as with a chunked upload: the body is counted as it arrives.
    total = MAX_UPLOAD_BODY_BYTES + 20 * CHUNK

    status, body, reads = _post_documents(client.app, total, with_length=False)

    assert status == 413
    assert body["error"]["code"] == "file_too_large"
    assert reads <= MAX_UPLOAD_BODY_BYTES // CHUNK + 1


def test_oversized_body_is_refused_before_the_api_key_check(client):
    from app.config import Settings, get_settings

    client.app.dependency_overrides[get_settings] = lambda: Settings(
        data_dir="unused", api_key="secret"
    )

    status, body, reads = _post_documents(client.app, MAX_UPLOAD_BODY_BYTES + 1, with_length=True)

    assert (status, body["error"]["code"], reads) == (413, "file_too_large", 0)


def test_other_routes_are_not_limited(client):
    response = client.post("/ask", json={"question": "x" * 10})

    assert response.status_code == 200
