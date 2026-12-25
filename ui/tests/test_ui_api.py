"""Tests for the lightweight FastAPI dashboard and replay endpoints."""

from fastapi.testclient import TestClient
from ui.app import create_app


def test_healthz_index_and_replay_endpoints() -> None:
    client = TestClient(create_app())

    h = client.get("/healthz")
    assert h.status_code == 200
    assert h.json() == {"status": "ok"}

    idx = client.get("/")
    assert idx.status_code == 200
    assert "Lightweight" in idx.text or "Trade Replay" in idx.text

    rep = client.get("/api/replay")
    assert rep.status_code == 200
    body = rep.json()
    assert "candles" in body
    assert "markers" in body
    assert "confidence" in body


def test_control_proxy_rejects_unknown_action() -> None:
    client = TestClient(create_app())
    r = client.post("/api/control/drop_database")
    assert r.status_code == 400
