"""Who can reach the API: loopback by default, token for other hosts."""

import pytest
from fastapi.testclient import TestClient

from backend.config import get_settings
from backend.main import app

TOKEN = "synthetic-test-token"


@pytest.fixture
def configure(monkeypatch):
    def apply(**env):
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        get_settings.cache_clear()

    yield apply
    monkeypatch.undo()
    get_settings.cache_clear()


def test_loopback_works_without_a_token():
    for host in ("127.0.0.1:8000", "localhost:8000", "[::1]:8000"):
        assert TestClient(app).get("/api/sources", headers={"host": host}).status_code == 200


def test_unknown_host_is_refused_so_dns_rebinding_fails():
    res = TestClient(app).get("/api/sources", headers={"host": "evil.example"})
    assert res.status_code == 403


def test_other_websites_cannot_call_the_api():
    client = TestClient(app)
    res = client.get("/api/sources", headers={"origin": "https://evil.example"})
    assert res.status_code == 403
    assert "access-control-allow-origin" not in res.headers
    res = client.post("/api/ingest/fixture", headers={"sec-fetch-site": "cross-site"})
    assert res.status_code == 403


def test_same_origin_requests_pass():
    headers = {"origin": "http://127.0.0.1:8000", "sec-fetch-site": "same-origin"}
    assert TestClient(app).post("/api/alerts/evaluate", headers=headers).status_code == 200


def test_remote_host_needs_a_configured_token(configure):
    configure(AEGIS_ALLOWED_HOSTS="mac.example.ts.net")
    client = TestClient(app, base_url="https://mac.example.ts.net")
    assert client.get("/api/sources").status_code == 403
    assert client.get("/").status_code == 200  # the page shell holds no health data


def test_token_by_header_or_session_cookie(configure):
    configure(AEGIS_ALLOWED_HOSTS="mac.example.ts.net", AEGIS_API_TOKEN=TOKEN)
    client = TestClient(app, base_url="https://mac.example.ts.net")
    assert client.get("/api/sources").status_code == 401
    ok = client.get("/api/sources", headers={"authorization": f"Bearer {TOKEN}"})
    assert ok.status_code == 200

    assert client.post("/api/session", json={"token": "wrong"}).status_code == 401
    res = client.post("/api/session", json={"token": TOKEN})
    assert res.status_code == 200
    cookie = res.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "secure" in cookie
    assert TOKEN not in cookie
    assert client.get("/api/sources").status_code == 200


def test_token_also_applies_on_loopback(configure):
    configure(AEGIS_API_TOKEN=TOKEN)
    assert TestClient(app).get("/api/sources").status_code == 401


def test_no_session_when_no_token_is_configured():
    assert TestClient(app).post("/api/session", json={"token": ""}).status_code == 401


def test_a_faked_local_host_header_does_not_let_another_machine_in():
    remote = TestClient(app, base_url="http://localhost", client=("192.168.1.50", 5000))
    assert remote.get("/api/sources").status_code == 403
    for peer in ("127.0.0.1", "::1"):
        near = TestClient(app, base_url="http://localhost", client=(peer, 5000))
        assert near.get("/api/sources").status_code == 200
