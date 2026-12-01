"""Uploading bytes that are already indexed returns the existing document instead of a copy."""

import sqlite3
from pathlib import Path

import pytest

from app.config import get_settings
from app.deps import get_metadata_store, get_vector_store
from app.main import app
from app.services.metadata import DuplicateContentError, MetadataStore
from tests.conftest import upload_text_file

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "app" / "migrations"
CONTENT = "The launch date is March 3. " * 20


def _vector_store():
    return get_vector_store(app.dependency_overrides[get_settings]())


def _chunk_document_ids() -> set[str]:
    records = _vector_store()._collection.get(include=["metadatas"])
    return {meta["document_id"] for meta in records["metadatas"]}


def test_second_upload_of_same_bytes_returns_existing_document(client):
    first = upload_text_file(client, "plan.txt", CONTENT)
    second = upload_text_file(client, "plan.txt", CONTENT)

    assert first.status_code == 201
    assert first.json()["duplicate"] is False
    assert second.status_code == 200
    body = second.json()
    assert body["duplicate"] is True
    assert body["id"] == first.json()["id"]
    assert body["num_chunks"] == first.json()["num_chunks"]
    assert len(client.get("/documents").json()["documents"]) == 1
    assert _chunk_document_ids() == {first.json()["id"]}


def test_duplicate_does_not_crowd_out_other_documents_in_answers(client):
    first = upload_text_file(client, "plan.txt", CONTENT).json()
    upload_text_file(client, "plan.txt", CONTENT)
    other = upload_text_file(client, "other.txt", "The launch venue is the town hall.").json()

    citations = client.post("/ask", json={"question": "launch?", "top_k": 4}).json()["citations"]
    assert sorted({c["document_id"] for c in citations}) == sorted([first["id"], other["id"]])


def test_same_bytes_under_another_name_is_a_duplicate_of_the_original(client):
    first = upload_text_file(client, "plan.txt", CONTENT).json()
    second = upload_text_file(client, "plan-copy.md", CONTENT)

    assert second.status_code == 200
    assert second.json()["id"] == first["id"]
    assert second.json()["filename"] == "plan.txt"


def test_different_bytes_are_indexed_separately(client):
    first = upload_text_file(client, "plan.txt", CONTENT)
    second = upload_text_file(client, "plan.txt", CONTENT + "Updated.")

    assert second.status_code == 201
    assert second.json()["id"] != first.json()["id"]
    assert len(client.get("/documents").json()["documents"]) == 2


def test_rejected_upload_does_not_reserve_its_hash(client):
    assert upload_text_file(client, "empty.txt", "   \n  ").status_code == 400
    assert upload_text_file(client, "empty.txt", "   \n  ").status_code == 400


def test_reupload_after_delete_indexes_again(client):
    first = upload_text_file(client, "plan.txt", CONTENT).json()
    assert client.delete(f"/documents/{first['id']}").status_code == 204

    again = upload_text_file(client, "plan.txt", CONTENT)
    assert again.status_code == 201
    assert again.json()["id"] != first["id"]
    assert _chunk_document_ids() == {again.json()["id"]}


def test_concurrent_duplicate_that_loses_the_insert_race_drops_its_chunks(client, monkeypatch):
    first = upload_text_file(client, "plan.txt", CONTENT).json()

    # Simulate a second request that checked for the hash before the first one was recorded.
    store = get_metadata_store(app.dependency_overrides[get_settings]())
    monkeypatch.setattr(store, "find_by_content_hash", lambda content_hash: None)

    second = upload_text_file(client, "plan.txt", CONTENT)
    assert second.status_code == 200
    assert second.json()["duplicate"] is True
    assert second.json()["id"] == first["id"]
    assert _chunk_document_ids() == {first["id"]}


def _insert(store: MetadataStore, document_id: str, content_hash: str | None) -> None:
    store.insert_document(
        document_id=document_id,
        filename=f"{document_id}.txt",
        content_type="text/plain",
        size_bytes=1,
        num_chunks=1,
        status="indexed",
        error=None,
        created_at="2026-01-01T00:00:00Z",
        content_hash=content_hash,
    )


def test_metadata_store_enforces_unique_hash(tmp_path):
    store = MetadataStore(str(tmp_path))
    _insert(store, "a", "h1")
    with pytest.raises(DuplicateContentError) as excinfo:
        _insert(store, "b", "h1")
    assert excinfo.value.existing["id"] == "a"
    assert store.get_document("b") is None
    assert store.find_by_content_hash("h1")["id"] == "a"


def test_metadata_store_allows_many_documents_without_hash(tmp_path):
    store = MetadataStore(str(tmp_path))
    _insert(store, "a", None)
    _insert(store, "b", None)
    assert store.count_documents() == 2


def test_metadata_store_still_raises_for_other_integrity_errors(tmp_path):
    store = MetadataStore(str(tmp_path))
    _insert(store, "a", "h1")
    with pytest.raises(sqlite3.IntegrityError):
        _insert(store, "a", "h2")


def test_migration_upgrades_a_database_created_before_hashes(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "askdocs.db"))
    conn.execute(
        "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    conn.executescript((MIGRATIONS_DIR / "001_init.sql").read_text(encoding="utf-8"))
    conn.execute("INSERT INTO schema_migrations VALUES (1, datetime('now'))")
    conn.execute(
        "INSERT INTO documents (id, filename, content_type, size_bytes, num_chunks, status, "
        "error, created_at) VALUES ('old', 'old.txt', 'text/plain', 1, 1, 'indexed', NULL, "
        "'2026-01-01T00:00:00Z')"
    )
    conn.commit()
    conn.close()

    store = MetadataStore(str(tmp_path))
    assert store.get_document("old")["content_hash"] is None
    _insert(store, "new", "h1")
    assert store.find_by_content_hash("h1")["id"] == "new"
    assert {row["id"] for row in store.list_documents()} == {"old", "new"}
