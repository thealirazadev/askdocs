"""Upload indexing: runs off the event loop, writes in batches, and rolls back on failure."""

import asyncio
import sqlite3
import threading
import time

import httpx
from fastapi.testclient import TestClient

from app.config import Settings
from app.deps import get_vector_store
from app.main import app
from app.routers import documents as documents_router
from app.services.answering import NO_PASSAGES_ANSWER
from app.services.chunking import chunk_text
from app.services.claude_client import Completion
from app.services.metadata import MetadataStore
from tests.conftest import upload_text_file

# About twelve 1000-character chunks.
LONG_TEXT = " ".join(f"sentence {i} about the quarterly plan." for i in range(300))


def _vector_store(tmp_data_dir):
    return get_vector_store(Settings(data_dir=tmp_data_dir))


def _stored_chunk_count(tmp_data_dir) -> int:
    return _vector_store(tmp_data_dir)._collection.count()


def test_large_document_is_written_in_batches(client, tmp_data_dir):
    store = _vector_store(tmp_data_dir)
    store._batch_size = 5
    calls = []
    original_add = store._collection.add

    def spy_add(**kwargs):
        calls.append(len(kwargs["ids"]))
        return original_add(**kwargs)

    store._collection.add = spy_add

    resp = upload_text_file(client, "plan.txt", LONG_TEXT)

    assert resp.status_code == 201
    num_chunks = resp.json()["num_chunks"]
    assert num_chunks == len(chunk_text(LONG_TEXT)) > 5
    assert max(calls) == 5
    assert sum(calls) == num_chunks
    assert _stored_chunk_count(tmp_data_dir) == num_chunks


def test_failed_batch_rolls_back_the_batches_already_written(client, tmp_data_dir):
    store = _vector_store(tmp_data_dir)
    store._batch_size = 5
    original_add = store._collection.add
    calls = []

    def flaky_add(**kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("disk full")
        return original_add(**kwargs)

    store._collection.add = flaky_add

    resp = upload_text_file(client, "plan.txt", LONG_TEXT)

    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "vector_store_error"
    assert _stored_chunk_count(tmp_data_dir) == 0
    assert client.get("/documents").json() == {"documents": []}


def test_metadata_failure_removes_the_chunks_it_left_behind(client, tmp_data_dir, monkeypatch):
    def broken_insert(self, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(MetadataStore, "insert_document", broken_insert)

    with TestClient(app, raise_server_exceptions=False) as raw_client:
        resp = upload_text_file(raw_client, "plan.txt", LONG_TEXT)

    assert resp.status_code == 500
    assert resp.json()["error"]["code"] == "internal_error"
    assert _stored_chunk_count(tmp_data_dir) == 0


def test_rollback_failure_does_not_hide_the_original_error(
    client, tmp_data_dir, monkeypatch, caplog
):
    store = _vector_store(tmp_data_dir)

    def broken_insert(self, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    def broken_delete(document_id):
        raise RuntimeError("chroma unavailable")

    monkeypatch.setattr(MetadataStore, "insert_document", broken_insert)
    monkeypatch.setattr(store, "delete_document", broken_delete)

    resp = upload_text_file(client, "plan.txt", LONG_TEXT)

    assert resp.status_code == 500
    unhandled = [r for r in caplog.records if r.getMessage() == "unhandled_error"]
    assert len(unhandled) == 1
    assert unhandled[0].exc_info[0] is sqlite3.OperationalError


def test_orphaned_chunks_are_never_cited(client, tmp_data_dir, mock_claude):
    upload_text_file(client, "real.txt", "The release ships in March.")
    _vector_store(tmp_data_dir).add_chunks(
        "orphan", "ghost.txt", chunk_text("The release ships in March, says the ghost.")
    )
    mock_claude.complete.return_value = Completion("It ships in March.\nSOURCES: 1, 2")

    body = client.post("/ask", json={"question": "When does the release ship?"}).json()

    assert {c["filename"] for c in body["citations"]} == {"real.txt"}
    prompt = mock_claude.complete.call_args.args[1]
    assert "ghost.txt" not in prompt


def test_orphaned_chunks_do_not_take_a_real_passages_slot(client, tmp_data_dir, mock_claude):
    upload_text_file(client, "real.txt", "Lunch menu: soup.")
    store = _vector_store(tmp_data_dir)
    store.add_chunks("orphan", "ghost.txt", chunk_text("The release ships in March."))
    mock_claude.complete.return_value = Completion("Soup.\nSOURCES: 1")

    body = client.post("/ask", json={"question": "When does the release ship?", "top_k": 1}).json()

    assert [c["filename"] for c in body["citations"]] == ["real.txt"]
    assert "ghost.txt" not in mock_claude.complete.call_args.args[1]


def test_only_orphaned_hits_skip_the_model(client, tmp_data_dir, mock_claude, monkeypatch):
    upload_text_file(client, "real.txt", "Lunch menu: soup.")
    store = _vector_store(tmp_data_dir)
    store.add_chunks("orphan", "ghost.txt", chunk_text("The release ships in March."))
    real_query = store.query
    monkeypatch.setattr(
        store, "query", lambda q, k: [h for h in real_query(q, k) if h["filename"] == "ghost.txt"]
    )

    body = client.post("/ask", json={"question": "When does the release ship?", "top_k": 1}).json()

    assert body == {"answer": NO_PASSAGES_ANSWER, "citations": [], "truncated": False}
    mock_claude.complete.assert_not_called()


def test_slow_indexing_does_not_block_other_requests(client, monkeypatch):
    real_index = documents_router.index_document
    indexing_started = threading.Event()
    started_at = []

    def slow_index(*args):
        started_at.append(time.monotonic())
        indexing_started.set()
        time.sleep(0.5)
        return real_index(*args)

    monkeypatch.setattr(documents_router, "index_document", slow_index)

    async def scenario():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            upload = asyncio.create_task(
                http.post("/documents", files={"file": ("a.txt", b"hello", "text/plain")})
            )
            while not indexing_started.is_set():
                await asyncio.sleep(0.01)
            health = await http.get("/health")
            health_seconds = time.monotonic() - started_at[0]
            assert (await upload).status_code == 201
        return health.status_code, health_seconds

    status_code, health_seconds = asyncio.run(scenario())
    assert status_code == 200
    # Measured from the moment indexing began: blocked behind it, /health would take 0.5 s.
    assert health_seconds < 0.3
