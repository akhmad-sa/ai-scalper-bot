"""Lightweight monitoring, control proxy, and Interactive Trade Replay dashboard API.

Contains ZERO research, backtest, data-download, or ML dependencies (AGENTS.md #6).
The Control Plane Bearer Token stays strictly server-side and is never sent to browsers.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

STATIC_DIR = Path(__file__).parent / "static"
REPLAY_FILE = Path(os.getenv("REPLAY_DATA_PATH", "/app/data/replay/sample_trades.json"))
CONTROL_URL = os.getenv("CONTROL_API_URL", "http://127.0.0.1:8080").rstrip("/")


def _auth_headers() -> dict[str, str]:
    token = os.getenv("CONTROL_API_TOKEN", "")
    if not token:
        return {}
    return {"Authorization": f"Bearer {token}"}


def create_app() -> FastAPI:
    app = FastAPI(title="AI Crypto Fast Scalper Dashboard", version="0.1.0")
    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(str(STATIC_DIR / "index.html"))

    @app.get("/api/status")
    async def api_status() -> JSONResponse:
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                resp = await client.get(f"{CONTROL_URL}/status", headers=_auth_headers())
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=503, detail=f"control plane unreachable: {exc}"
            ) from exc
        if resp.status_code != 200:
            raise HTTPException(status_code=resp.status_code, detail=resp.text)
        return JSONResponse(resp.json())

    @app.get("/api/metrics")
    async def api_metrics() -> PlainTextResponse:
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                resp = await client.get(f"{CONTROL_URL}/metrics", headers=_auth_headers())
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=503, detail=f"control plane unreachable: {exc}"
            ) from exc
        if resp.status_code != 200:
            raise HTTPException(status_code=resp.status_code, detail=resp.text)
        return PlainTextResponse(resp.text, media_type="text/plain; version=0.0.4")

    @app.post("/api/control/{action}")
    async def api_control(action: str, payload: dict[str, Any] | None = None) -> JSONResponse:
        if action not in {"start", "stop", "kill", "reload", "debug"}:
            raise HTTPException(status_code=400, detail=f"unsupported action `{action}`")
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    f"{CONTROL_URL}/{action}",
                    headers=_auth_headers(),
                    json=payload or {},
                )
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=503, detail=f"control plane unreachable: {exc}"
            ) from exc
        return JSONResponse(resp.json(), status_code=resp.status_code)

    @app.get("/api/replay")
    async def api_replay() -> JSONResponse:
        if REPLAY_FILE.exists():
            data = json.loads(REPLAY_FILE.read_text(encoding="utf-8"))
            return JSONResponse(data)
        # Empty placeholder payload when no live/paper replay dump exists yet.
        return JSONResponse(
            {
                "symbol": "BTCUSDT",
                "timeframe": "1m",
                "candles": [],
                "ema_fast": [],
                "vwap": [],
                "markers": [],
                "confidence": [],
                "note": "No trade replay file recorded yet in data/replay/.",
            }
        )

    return app


app = create_app()
