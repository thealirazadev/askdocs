"""Vector store setup."""

import logging

from app.services.chunking import Chunk
from app.services.vectorstore import VectorStore


def test_chroma_usage_telemetry_is_off(tmp_path):
    store = VectorStore(str(tmp_path))

    assert store._client.get_settings().anonymized_telemetry is False


def test_opening_and_using_the_store_logs_no_telemetry_errors(tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger="chromadb.telemetry")

    store = VectorStore(str(tmp_path))
    store.add_chunks("doc", "a.txt", [Chunk(0, "hello world", 0, 11)])
    store.query("hello", 1)

    assert [r for r in caplog.records if r.name.startswith("chromadb.telemetry")] == []
