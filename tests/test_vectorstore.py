"""Vector store setup."""

import logging

import chromadb
import pytest

from app.errors import VectorStoreError
from app.services.chunking import Chunk
from app.services.vectorstore import _CHROMA_SETTINGS, COLLECTION_NAME, VectorStore


def test_chroma_usage_telemetry_is_off(tmp_path):
    store = VectorStore(str(tmp_path))

    assert store._client.get_settings().anonymized_telemetry is False


def test_opening_and_using_the_store_logs_no_telemetry_errors(tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger="chromadb.telemetry")

    store = VectorStore(str(tmp_path))
    store.add_chunks("doc", "a.txt", [Chunk(0, "hello world", 0, 11)])
    store.query("hello", 1)

    assert [r for r in caplog.records if r.name.startswith("chromadb.telemetry")] == []


def _any_model_is_the_bundled_one(monkeypatch):
    # sentence-transformers is not installed in the test environment; the check under test only
    # looks at the configured name.
    from chromadb.utils import embedding_functions

    from app.services import vectorstore

    monkeypatch.setattr(
        vectorstore,
        "build_embedding_function",
        lambda name: embedding_functions.DefaultEmbeddingFunction(),
    )


def test_reopening_the_index_with_another_embedding_model_is_refused(tmp_path, monkeypatch):
    _any_model_is_the_bundled_one(monkeypatch)
    store = VectorStore(str(tmp_path))
    store.add_chunks("doc", "a.txt", [Chunk(0, "hello world", 0, 11)])

    with pytest.raises(VectorStoreError, match="EMBEDDING_MODEL unset, but it is now 'other'"):
        VectorStore(str(tmp_path), "other")

    assert VectorStore(str(tmp_path)).query("hello", 1)[0]["document_id"] == "doc"


def test_an_index_without_a_recorded_model_adopts_the_configured_one(tmp_path, monkeypatch):
    _any_model_is_the_bundled_one(monkeypatch)
    legacy = chromadb.PersistentClient(path=str(tmp_path / "chroma"), settings=_CHROMA_SETTINGS)
    legacy.get_or_create_collection(COLLECTION_NAME)

    VectorStore(str(tmp_path), "custom-model")

    with pytest.raises(VectorStoreError, match="built with EMBEDDING_MODEL 'custom-model'"):
        VectorStore(str(tmp_path))
