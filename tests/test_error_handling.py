"""Framework errors: what reaches the log and what reaches the client."""

import io
import json
import logging

import pytest


@pytest.fixture
def json_logs():
    from app.logging import JsonFormatter

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    previous_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.INFO)

    def lines():
        return [json.loads(line) for line in stream.getvalue().splitlines() if line]

    yield lines
    root.removeHandler(handler)
    root.setLevel(previous_level)


def test_validation_error_log_leaves_out_the_question_text(client, json_logs):
    question = "confidential-merger-plan " * 100  # over the 2000 character limit

    response = client.post("/ask", json={"question": question})

    assert response.status_code == 422
    [line] = [entry for entry in json_logs() if entry["message"] == "validation_error"]
    assert "confidential-merger-plan" not in json.dumps(line)
    assert line["errors"] == [{"loc": ["body", "question"], "type": "string_too_long"}]


def test_validation_error_log_leaves_out_a_blank_question_input(client, json_logs):
    response = client.post("/ask", json={"question": "   ", "top_k": 99})

    assert response.status_code == 422
    [line] = [entry for entry in json_logs() if entry["message"] == "validation_error"]
    assert {(tuple(e["loc"]), e["type"]) for e in line["errors"]} == {
        (("body", "question"), "value_error"),
        (("body", "top_k"), "less_than_equal"),
    }
    assert all(set(e) == {"loc", "type"} for e in line["errors"])
