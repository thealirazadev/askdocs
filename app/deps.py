"""Shared FastAPI dependencies: settings, auth, and service and model-client singletons.

Store instances are cached by data_dir (and, for the vector store, embedding_model) rather than
via functools.lru_cache on a zero-arg call, so that the FastAPI dependency-override mechanism
used in tests (overriding get_settings) is honored: each distinct data_dir gets its own
singleton. These caches are the only module-level mutable state (see docs/decisions.md).

Sync dependencies run in worker threads, so the first requests after startup can arrive
together. Stores are built under a lock: two MetadataStores opening a fresh database at once race
each other's migrations and fail, and two VectorStores would each backfill the keyword index.
"""

import hmac
import threading

from fastapi import Depends, Header

from app.config import Settings, get_settings
from app.errors import UnauthorizedError
from app.services.claude_client import ClaudeClient
from app.services.metadata import MetadataStore
from app.services.vectorstore import VectorStore

_metadata_stores: dict[str, MetadataStore] = {}
_vector_stores: dict[tuple[str, str], VectorStore] = {}
_claude_clients: dict[tuple, ClaudeClient] = {}
_stores_lock = threading.RLock()


def get_metadata_store(settings: Settings = Depends(get_settings)) -> MetadataStore:
    store = _metadata_stores.get(settings.data_dir)
    if store is None:
        with _stores_lock:
            store = _metadata_stores.get(settings.data_dir)
            if store is None:
                store = MetadataStore(settings.data_dir)
                _metadata_stores[settings.data_dir] = store
    return store


def get_vector_store(settings: Settings = Depends(get_settings)) -> VectorStore:
    key = (settings.data_dir, settings.embedding_model)
    store = _vector_stores.get(key)
    if store is None:
        with _stores_lock:
            store = _vector_stores.get(key)
            if store is None:
                store = VectorStore(settings.data_dir, settings.embedding_model)
                _backfill_keyword_index(store, get_metadata_store(settings))
                _vector_stores[key] = store
    return store


def _backfill_keyword_index(vector_store: VectorStore, metadata_store: MetadataStore) -> None:
    """Index documents uploaded before keyword search existed, once per process.

    Their text is already in Chroma, so nothing has to be uploaded again.
    """
    for document in metadata_store.unsearchable_documents():
        chunks = vector_store.chunks(document["id"])
        metadata_store.index_chunks(document["id"], document["filename"], chunks)


def get_claude_client(settings: Settings = Depends(get_settings)) -> ClaudeClient:
    """One client per configuration, so its HTTP connection pool is reused across questions.

    Building a fresh anthropic.Anthropic per request opened a new connection pool, and a new TLS
    handshake, for every question.
    """
    key = (
        settings.anthropic_api_key,
        settings.claude_model,
        settings.claude_timeout_seconds,
        settings.claude_max_retries,
        settings.claude_max_tokens,
    )
    client = _claude_clients.get(key)
    if client is None:
        client = ClaudeClient(
            api_key=settings.anthropic_api_key,
            model=settings.claude_model,
            timeout=settings.claude_timeout_seconds,
            max_retries=settings.claude_max_retries,
            max_tokens=settings.claude_max_tokens,
        )
        _claude_clients[key] = client
    return client


def reset_store_caches() -> None:
    """Test-only helper: drop cached singletons so a fresh data_dir gets fresh stores."""
    _metadata_stores.clear()
    _vector_stores.clear()
    _claude_clients.clear()


def require_api_key(
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    settings: Settings = Depends(get_settings),
) -> None:
    """Enforce X-API-Key on data routes when API_KEY is configured; open when unset.

    Comparison is constant-time. Never logs the key or the header value. Both sides are compared
    as bytes: compare_digest raises TypeError on a str with non-ASCII characters, which a header
    can carry, and that would answer a wrong key with a 500 instead of a 401.
    """
    if not settings.api_key:
        return
    if not x_api_key or not hmac.compare_digest(
        x_api_key.encode("utf-8"), settings.api_key.encode("utf-8")
    ):
        raise UnauthorizedError("Missing or invalid API key.")
