"""Tests for the lightweight FastAPI dashboard login auth and replay endpoints."""

from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from ui.app import SESSION_COOKIE, create_app


def _write_env(
    tmp_path: Path,
    user: str = "operator",
    pwd: str = "s3cr3t-pass",
    control_token: str = "ctrl-token-test-1234567890",
) -> Path:
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"# test env\n"
        f"DASHBOARD_USERNAME={user}\n"
        f"DASHBOARD_PASSWORD={pwd}\n"
        f"CONTROL_API_TOKEN={control_token}\n",
        encoding="utf-8",
    )
    return env_file


def test_fail_closed_when_dashboard_credentials_missing(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("DASHBOARD_USERNAME", raising=False)
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    client = TestClient(create_app(env_path=tmp_path / "missing.env"))

    assert client.get("/healthz").status_code == 200
    assert client.get("/", follow_redirects=False).status_code == 503
    assert client.get("/api/replay").status_code == 503
    assert client.get("/api/status").status_code == 503
    assert client.post("/login", data={"username": "a", "password": "b"}).status_code == 503


def test_unauthenticated_requests_are_blocked(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("DASHBOARD_USERNAME", raising=False)
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    client = TestClient(create_app(env_path=_write_env(tmp_path)))

    assert client.get("/healthz").status_code == 200
    assert client.get("/login").status_code == 200

    root = client.get("/", follow_redirects=False)
    assert root.status_code == 303
    assert root.headers["location"] == "/login"

    assert client.get("/api/status").status_code == 401
    assert client.get("/api/metrics").status_code == 401
    assert client.get("/api/replay").status_code == 401
    assert client.post("/api/control/start").status_code == 401


def test_login_logout_flow_and_authenticated_routes(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("DASHBOARD_USERNAME", raising=False)
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    client = TestClient(create_app(env_path=_write_env(tmp_path, "admin", "strong-pass-123")))

    bad = client.post(
        "/login",
        data={"username": "admin", "password": "wrong"},
        follow_redirects=False,
    )
    assert bad.status_code == 401
    assert "Invalid username or password" in bad.text
    assert SESSION_COOKIE not in bad.cookies

    ok = client.post(
        "/login",
        data={"username": "admin", "password": "strong-pass-123"},
        follow_redirects=False,
    )
    assert ok.status_code == 303
    assert ok.headers["location"] == "/"
    set_cookie = ok.headers["set-cookie"].lower()
    assert "httponly" in set_cookie
    assert "samesite=lax" in set_cookie

    idx = client.get("/")
    assert idx.status_code == 200
    assert "Trade Replay" in idx.text
    assert "Logout" in idx.text
    assert "lightweight-charts" not in idx.text
    assert "trades-body" in idx.text
    assert "/api/control/debug" in idx.text

    rep = client.get("/api/replay")
    assert rep.status_code == 200
    body = rep.json()
    assert "candles" in body
    assert "markers" in body
    assert "confidence" in body

    assert client.post("/api/control/drop_database").status_code == 400

    out = client.post("/logout", follow_redirects=False)
    assert out.status_code == 303
    assert out.headers["location"] == "/login"
    assert client.get("/api/replay").status_code == 401


def test_api_status_proxy_unreachable_and_ok(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CONTROL_API_TOKEN", "")
    monkeypatch.setenv("DASHBOARD_USERNAME", "")
    monkeypatch.setenv("DASHBOARD_PASSWORD", "")
    env_file = _write_env(tmp_path, "admin", "strong-pass-123", "token-from-dotenv")
    client = TestClient(create_app(env_path=env_file))

    login = client.post(
        "/login",
        data={"username": "admin", "password": "strong-pass-123"},
        follow_redirects=False,
    )
    assert login.status_code == 303

    async def _fail_get(self, url, headers=None, **kwargs):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(httpx.AsyncClient, "get", _fail_get)
    down = client.get("/api/status")
    assert down.status_code == 503
    assert "control plane unreachable" in down.json()["detail"]

    captured: dict[str, str] = {}

    async def _ok_get(self, url, headers=None, **kwargs):
        captured["url"] = str(url)
        captured["auth"] = (headers or {}).get("Authorization", "")
        return httpx.Response(200, json={"running": True, "mode": "paper"})

    monkeypatch.setattr(httpx.AsyncClient, "get", _ok_get)
    up = client.get("/api/status")
    assert up.status_code == 200
    assert up.json() == {"running": True, "mode": "paper"}
    assert captured["url"].endswith("/status")
    assert captured["auth"] == "Bearer token-from-dotenv"
