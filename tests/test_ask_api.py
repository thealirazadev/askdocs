import re

from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.deps import get_claude_client, reset_store_caches
from app.errors import ModelApiError, ModelRateLimitedError
from app.main import app
from app.services.claude_client import Completion
from tests.conftest import upload_text_file


def test_ask_returns_answer_and_citations(client, mock_claude):
    upload_text_file(client, "handbook.md", "Refunds are available within 30 days of purchase.")

    resp = client.post("/ask", json={"question": "What is the refund policy?"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["answer"] == mock_claude.complete.return_value.text
    assert len(body["citations"]) >= 1
    citation = body["citations"][0]
    assert citation["filename"] == "handbook.md"
    assert citation["document_id"]
    assert isinstance(citation["chunk_index"], int)


def test_ask_empty_question_returns_422(client):
    resp = client.post("/ask", json={"question": ""})
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "validation_error"


def test_ask_over_long_question_returns_422(client):
    resp = client.post("/ask", json={"question": "a" * 2001})
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "validation_error"


def test_ask_empty_corpus_returns_friendly_200(client):
    resp = client.post("/ask", json={"question": "Anything in here?"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["citations"] == []
    assert "No documents have been indexed" in body["answer"]


def test_ask_model_api_error_returns_502(client, mock_claude):
    upload_text_file(client, "handbook.md", "Some content to retrieve.")
    mock_claude.complete.side_effect = ModelApiError("The Claude API request failed.")

    resp = client.post("/ask", json={"question": "What does the handbook say?"})
    assert resp.status_code == 502
    assert resp.json()["error"]["code"] == "model_api_error"


def _two_documents(client):
    upload_text_file(client, "refunds.md", "Refunds are available within 30 days of purchase.")
    upload_text_file(client, "hello.md", "Hello world, this file is about greetings.")


def test_citations_are_only_the_passages_the_answer_used(client, mock_claude):
    _two_documents(client)

    def answer(system, user):
        number = re.search(r'<passage number="(\d+)" source="refunds\.md"', user).group(1)
        return Completion(f"Refunds are available within 30 days.\nSOURCES: {number}")

    mock_claude.complete.side_effect = answer

    body = client.post("/ask", json={"question": "What is the refund window?"}).json()

    assert body["answer"] == "Refunds are available within 30 days."
    assert [c["filename"] for c in body["citations"]] == ["refunds.md"]


def test_an_answer_with_no_sources_has_no_citations(client, mock_claude):
    _two_documents(client)
    mock_claude.complete.return_value = Completion("The documents do not say.\nSOURCES: none")

    body = client.post("/ask", json={"question": "What is the CEO's name?"}).json()

    assert body == {"answer": "The documents do not say.", "citations": [], "truncated": False}


def test_an_answer_cut_off_at_max_tokens_is_flagged(client, mock_claude):
    _two_documents(client)
    mock_claude.complete.return_value = Completion("Refunds are available within", truncated=True)

    body = client.post("/ask", json={"question": "What is the refund window?"}).json()

    assert body["truncated"] is True
    assert body["answer"] == "Refunds are available within"
    assert len(body["citations"]) == 2


def test_a_finished_answer_is_not_flagged(client, mock_claude):
    _two_documents(client)
    mock_claude.complete.return_value = Completion("Thirty days.\nSOURCES: 1")

    body = client.post("/ask", json={"question": "What is the refund window?"}).json()

    assert body["truncated"] is False


def test_a_missing_or_bad_sources_line_keeps_every_passage(client, mock_claude):
    _two_documents(client)
    for reply in ("An answer without the line.", "An answer.\nSOURCES: 9"):
        mock_claude.complete.return_value = Completion(reply)
        body = client.post("/ask", json={"question": "Refunds or greetings?"}).json()
        assert len(body["citations"]) == 2
        assert "SOURCES" not in body["answer"]


def test_rate_limited_model_returns_503_with_retry_after(client, mock_claude):
    upload_text_file(client, "handbook.md", "Refunds are available within 30 days.")
    mock_claude.complete.side_effect = ModelRateLimitedError("busy", retry_after=7)

    resp = client.post("/ask", json={"question": "What is the refund policy?"})

    assert resp.status_code == 503
    assert resp.headers["Retry-After"] == "7"
    assert resp.json()["error"] == {"code": "model_rate_limited", "message": "busy"}


def test_missing_model_key_returns_503_but_empty_corpus_still_answers(tmp_data_dir):
    settings = Settings(anthropic_api_key="", data_dir=tmp_data_dir, api_key="")
    app.dependency_overrides[get_settings] = lambda: settings
    reset_store_caches()
    try:
        with TestClient(app) as http:
            empty = http.post("/ask", json={"question": "Anything?"})
            upload_text_file(http, "handbook.md", "Refunds are available within 30 days.")
            resp = http.post("/ask", json={"question": "What is the refund policy?"})
    finally:
        app.dependency_overrides.clear()
        reset_store_caches()

    assert empty.status_code == 200
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "model_not_configured"


def test_model_client_is_reused_across_requests():
    settings = Settings(anthropic_api_key="k", data_dir="unused")
    other_model = Settings(anthropic_api_key="k", data_dir="unused", claude_model="other")
    try:
        first = get_claude_client(settings)
        assert get_claude_client(settings) is first
        assert get_claude_client(other_model) is not first
    finally:
        reset_store_caches()
