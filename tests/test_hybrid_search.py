"""Keyword search over chunks, fused with vector search by reciprocal rank."""

from app.config import get_settings
from app.deps import get_metadata_store, get_vector_store, reset_store_caches
from app.main import app
from app.services.answering import fuse
from app.services.chunking import Chunk
from app.services.claude_client import Completion
from app.services.metadata import MetadataStore
from app.services.vectorstore import VectorStore
from tests.conftest import upload_text_file


def _hit(document_id, index=0):
    return {"document_id": document_id, "filename": "f.md", "chunk_index": index, "text": "t"}


def _store(tmp_data_dir, *texts):
    store = MetadataStore(tmp_data_dir)
    chunks = [Chunk(i, text, 0, len(text)) for i, text in enumerate(texts)]
    store.insert_document(
        document_id="doc",
        filename="runbook.md",
        content_type="text/markdown",
        size_bytes=1,
        num_chunks=len(chunks),
        status="indexed",
        error=None,
        created_at="2026-01-01T00:00:00Z",
        chunks=chunks,
    )
    return store


def test_chunk_in_both_rankings_outranks_chunks_in_one():
    vector = [_hit("a"), _hit("b")]
    keyword = [_hit("c"), _hit("b")]

    fused = fuse([vector, keyword], top_k=3)

    assert [hit["document_id"] for hit in fused] == ["b", "a", "c"]
    assert fused[0]["score"] < 1.0


def test_first_in_every_ranking_scores_one_and_top_k_cuts_the_list():
    fused = fuse([[_hit("a"), _hit("b")], [_hit("a")]], top_k=1)

    assert fused == [_hit("a") | {"score": 1.0}]


def test_keyword_search_matches_any_word_and_ranks_by_bm25(tmp_data_dir):
    store = _store(
        tmp_data_dir,
        "Restart the worker when ERR_4417 appears twice.",
        "The worker pool scales with queue depth.",
        "Holiday schedule for the support team.",
    )

    hits = store.search_chunks("What does ERR_4417 mean for the worker?", 5)

    assert [hit["chunk_index"] for hit in hits] == [0, 1]
    assert hits[0]["filename"] == "runbook.md"


def test_query_syntax_in_a_question_is_matched_as_text(tmp_data_dir):
    store = _store(tmp_data_dir, "Use NEAR for proximity and AND for both.")

    assert store.search_chunks('NEAR(a b) AND "x OR * col:', 5)
    assert store.search_chunks("?!", 5) == []


def test_deleting_a_document_removes_it_from_keyword_search(tmp_data_dir):
    store = _store(tmp_data_dir, "Rotate the signing keys every quarter.")

    store.delete_document("doc")

    assert store.search_chunks("signing keys", 5) == []


def test_ask_cites_a_keyword_match_that_vector_search_missed(client, mock_claude, monkeypatch):
    upload_text_file(client, "runbook.md", "Restart the worker when ERR_4417 appears twice.")
    monkeypatch.setattr(VectorStore, "query", lambda self, question, top_k: [])
    mock_claude.complete.return_value = Completion("Restart the worker.\nSOURCES: 1")

    response = client.post("/ask", json={"question": "What fixes ERR_4417?"})

    assert [c["filename"] for c in response.json()["citations"]] == ["runbook.md"]


def test_documents_indexed_before_keyword_search_are_backfilled(client):
    upload_text_file(client, "runbook.md", "Restart the worker when ERR_4417 appears twice.")
    settings = app.dependency_overrides[get_settings]()
    metadata = get_metadata_store(settings)
    with metadata._conn:
        metadata._conn.execute("DELETE FROM chunk_search")
    assert metadata.unsearchable_documents()

    reset_store_caches()
    get_vector_store(settings)

    assert not get_metadata_store(settings).unsearchable_documents()
    assert get_metadata_store(settings).search_chunks("ERR_4417", 5)[0]["chunk_index"] == 0
