import json

import httpx
import pytest

from cli.askdocs_cli import (
    _print_error_and_exit,
    build_parser,
    cmd_add,
    cmd_ask,
    cmd_delete,
    cmd_list,
)


def test_parser_defaults():
    parser = build_parser()
    args = parser.parse_args(["list"])
    assert args.base_url == "http://127.0.0.1:8000"
    assert args.api_key == ""
    assert args.command == "list"


def test_parser_waits_longer_than_the_server_may_spend_on_a_question(monkeypatch):
    # The server allows CLAUDE_TIMEOUT_SECONDS (60) per attempt and two retries by default.
    assert build_parser().parse_args(["list"]).timeout > 3 * 60
    monkeypatch.setenv("ASKDOCS_TIMEOUT", "15")
    assert build_parser().parse_args(["list"]).timeout == 15
    assert build_parser().parse_args(["--timeout", "5", "list"]).timeout == 5


@pytest.mark.parametrize("value", ["abc", "0", "-1", "nan", "inf"])
def test_parser_rejects_a_bad_timeout(monkeypatch, value):
    with pytest.raises(SystemExit) as flag:
        build_parser().parse_args(["--timeout", value, "list"])
    assert flag.value.code == 2
    monkeypatch.setenv("ASKDOCS_TIMEOUT", value)
    with pytest.raises(SystemExit) as env:
        build_parser().parse_args(["list"])
    assert env.value.code == 2


def test_parser_add_requires_path():
    parser = build_parser()
    args = parser.parse_args(["add", "notes.txt"])
    assert args.command == "add"
    assert args.path == "notes.txt"


def test_parser_ask_requires_question():
    parser = build_parser()
    args = parser.parse_args(["ask", "What is this?"])
    assert args.question == "What is this?"


def test_parser_delete_requires_id():
    parser = build_parser()
    args = parser.parse_args(["delete", "abc123"])
    assert args.id == "abc123"


def _mock_client(handler):
    transport = httpx.MockTransport(handler)
    return httpx.Client(base_url="http://testserver", transport=transport)


def test_cmd_add_uploads_file(tmp_path, capsys):
    path = tmp_path / "notes.txt"
    path.write_text("hello world")

    def handler(request):
        assert request.url.path == "/documents"
        return httpx.Response(
            201, json={"id": "abc", "filename": "notes.txt", "num_chunks": 1, "status": "indexed"}
        )

    client = _mock_client(handler)
    cmd_add(client, str(path))
    out = capsys.readouterr().out
    assert "notes.txt" in out
    assert "abc" in out


def test_cmd_list_prints_documents(capsys):
    def handler(request):
        assert request.url.path == "/documents"
        return httpx.Response(
            200,
            json={
                "documents": [
                    {"id": "abc", "filename": "a.txt", "num_chunks": 2, "status": "indexed"}
                ]
            },
        )

    client = _mock_client(handler)
    cmd_list(client)
    out = capsys.readouterr().out
    assert "a.txt" in out


def test_cmd_delete(capsys):
    def handler(request):
        assert request.url.path == "/documents/abc"
        assert request.method == "DELETE"
        return httpx.Response(204)

    client = _mock_client(handler)
    cmd_delete(client, "abc")
    out = capsys.readouterr().out
    assert "abc" in out


def test_cmd_ask_prints_answer_and_citations(capsys):
    def handler(request):
        assert request.url.path == "/ask"
        body = json.loads(request.content)
        assert body["question"] == "What is this?"
        return httpx.Response(
            200,
            json={
                "answer": "It is a test.",
                "citations": [
                    {
                        "document_id": "abc",
                        "filename": "a.txt",
                        "chunk_index": 0,
                        "snippet": "test snippet",
                        "score": 0.9,
                    }
                ],
            },
        )

    client = _mock_client(handler)
    cmd_ask(client, "What is this?")
    out = capsys.readouterr().out
    assert "It is a test." in out
    assert "a.txt" in out


def test_cmd_ask_says_when_the_answer_was_cut_off(capsys):
    def handler(request):
        return httpx.Response(
            200, json={"answer": "Refunds are", "citations": [], "truncated": True}
        )

    cmd_ask(_mock_client(handler), "What is the refund window?")
    assert "cut off" in capsys.readouterr().out


def test_cmd_ask_raises_on_error_response():
    def handler(request):
        return httpx.Response(422, json={"error": {"code": "validation_error", "message": "bad"}})

    client = _mock_client(handler)
    with pytest.raises(httpx.HTTPStatusError):
        cmd_ask(client, "")


def test_cmd_add_reports_duplicate(tmp_path, capsys):
    path = tmp_path / "copy.txt"
    path.write_text("hello world")

    def handler(request):
        return httpx.Response(
            200,
            json={
                "id": "abc",
                "filename": "notes.txt",
                "num_chunks": 1,
                "status": "indexed",
                "duplicate": True,
            },
        )

    cmd_add(_mock_client(handler), str(path))
    out = capsys.readouterr().out
    assert "Already indexed as notes.txt" in out
    assert "abc" in out


@pytest.mark.parametrize("document_id", ["../ask", "abc?x=1", "a/b"])
def test_cmd_delete_keeps_the_whole_id_in_one_path_segment(document_id, capsys):
    seen = []

    def handler(request):
        seen.append(request.url.raw_path.decode())
        return httpx.Response(204)

    cmd_delete(_mock_client(handler), document_id)

    assert len(seen) == 1
    assert seen[0].startswith("/documents/")
    assert "/" not in seen[0].removeprefix("/documents/")
    assert "?" not in seen[0]


@pytest.mark.parametrize("body", ["[1, 2]", '"Bad gateway"', '{"error": "busy"}'])
def test_an_error_body_of_another_shape_still_prints_a_message(body, capsys):
    request = httpx.Request("GET", "http://testserver/documents")
    response = httpx.Response(502, text=body, request=request)
    error = httpx.HTTPStatusError("bad", request=request, response=response)

    with pytest.raises(SystemExit) as exit_info:
        _print_error_and_exit(error)

    assert exit_info.value.code == 1
    assert "Request failed with status 502." in capsys.readouterr().err
