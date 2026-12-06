"""Turn uploaded bytes into an indexed document across the vector and metadata stores.

Extraction, chunking, and embedding are CPU-bound and can take seconds for a large PDF, so the
upload route runs index_document in a worker thread rather than on the event loop.

The two stores have no shared transaction. Chunks are written first because they are the slow,
failure-prone part; if anything after that fails, the chunks already written for the document are
deleted before the error propagates, so a failed upload never leaves searchable chunks behind for
a document that GET /documents cannot list and DELETE /documents cannot remove.
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from app.errors import EmptyDocumentError
from app.services.chunking import chunk_text
from app.services.extraction import extract_text
from app.services.metadata import MetadataStore
from app.services.vectorstore import VectorStore

logger = logging.getLogger("askdocs.ingestion")


@dataclass
class IndexedDocument:
    id: str
    filename: str
    num_chunks: int


def index_document(
    data: bytes,
    filename: str,
    content_type: str,
    vector_store: VectorStore,
    metadata_store: MetadataStore,
    content_hash: str | None = None,
) -> IndexedDocument:
    text = extract_text(data, content_type)
    if not text.strip():
        raise EmptyDocumentError("The file contained no extractable text.")

    chunks = chunk_text(text)
    document_id = uuid.uuid4().hex
    created_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    try:
        vector_store.add_chunks(document_id, filename, chunks)
        metadata_store.insert_document(
            document_id=document_id,
            filename=filename,
            content_type=content_type,
            size_bytes=len(data),
            num_chunks=len(chunks),
            status="indexed",
            error=None,
            created_at=created_at,
            content_hash=content_hash,
            chunks=chunks,
        )
    except BaseException:
        _discard_chunks(vector_store, document_id)
        raise

    return IndexedDocument(id=document_id, filename=filename, num_chunks=len(chunks))


def _discard_chunks(vector_store: VectorStore, document_id: str) -> None:
    """Best-effort cleanup; the original error is what the caller needs to see."""
    try:
        vector_store.delete_document(document_id)
    except Exception:
        logger.exception("chunk_rollback_failed", extra={"document_id": document_id})
    else:
        logger.warning("chunk_rollback", extra={"document_id": document_id})
