import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.deps import reset_store_caches
from app.main import app
from app.routers.ask import get_claude_client


@pytest.fixture
def auth_client(tmp_data_dir, mock_claude):
    test_settings = Settings(
        anthropic_api_key="test-key",
        data_dir=tmp_data_dir,
        api_key="secret-key",
    )

    app.dependency_overrides[get_settings] = lambda: test_settings
    app.dependency_overrides[get_claude_client] = lambda: mock_claude
    reset_store_caches()

    with TestClient(app) as test_client:
        yield test_client

    app.dependency_overrides.clear()
    reset_store_caches()


def test_open_when_api_key_unset(client):
    resp = client.get("/documents")
    assert resp.status_code == 200


def test_health_open_even_when_api_key_set(auth_client):
    resp = auth_client.get("/health")
    assert resp.status_code == 200


def test_missing_key_returns_401(auth_client):
    resp = auth_client.get("/documents")
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "unauthorized"


def test_wrong_key_returns_401(auth_client):
    resp = auth_client.get("/documents", headers={"X-API-Key": "wrong"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "unauthorized"


def test_non_ascii_key_returns_401(auth_client):
    # Header values are decoded as Latin-1, so a byte above 0x7f arrives as a non-ASCII str.
    resp = auth_client.get("/documents", headers={"X-API-Key": "caf\xe9".encode("latin-1")})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "unauthorized"


def test_correct_key_succeeds(auth_client):
    resp = auth_client.get("/documents", headers={"X-API-Key": "secret-key"})
    assert resp.status_code == 200


def test_ask_requires_key(auth_client):
    resp = auth_client.post("/ask", json={"question": "hello"})
    assert resp.status_code == 401


def test_ask_with_correct_key_succeeds(auth_client):
    resp = auth_client.post("/ask", json={"question": "hello"}, headers={"X-API-Key": "secret-key"})
    assert resp.status_code == 200


def _start_app(tmp_path, api_key: str) -> list[dict]:
    """Import the app in a fresh interpreter and return its JSON log lines."""
    import json
    import os
    import subprocess
    import sys
    from pathlib import Path

    repo = Path(__file__).resolve().parent.parent
    env = {
        **os.environ,
        "PYTHONPATH": str(repo),
        "API_KEY": api_key,
        "DATA_DIR": str(tmp_path / "data"),
        "ANTHROPIC_API_KEY": "",
    }
    # cwd=tmp_path: no .env file is read from the repository.
    result = subprocess.run(
        [sys.executable, "-c", "import app.main"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    return [json.loads(line) for line in result.stdout.splitlines() if line.strip()]


def test_startup_warns_when_data_routes_are_open(tmp_path):
    lines = _start_app(tmp_path, api_key="")
    warnings = [line for line in lines if line["level"] == "WARNING"]
    assert len(warnings) == 1
    assert "API_KEY is not set" in warnings[0]["message"]


def test_startup_is_quiet_when_api_key_is_set(tmp_path):
    lines = _start_app(tmp_path, api_key="secret-key")
    assert [line for line in lines if line["level"] == "WARNING"] == []
    assert "secret-key" not in str(lines)
