"""Lightweight monitoring, control proxy, and Interactive Trade Replay dashboard API.

Contains ZERO research, backtest, data-download, or ML dependencies (AGENTS.md #6).
The Control Plane Bearer Token and dashboard credentials stay strictly server-side
and are never sent to browsers or logged.
"""

from __future__ import annotations

import hmac
import html
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles

STATIC_DIR = Path(__file__).parent / "static"
REPLAY_FILE = Path(os.getenv("REPLAY_DATA_PATH", "/app/data/replay/sample_trades.json"))
CONTROL_URL = os.getenv("CONTROL_API_URL", "http://127.0.0.1:8080").rstrip("/")
DEFAULT_ENV_PATH = Path(os.getenv("CONFIG_ENV_PATH", "/app/config/.env"))

SESSION_COOKIE = "scalper_session"
SESSION_TTL_SECONDS = 86_400
MAX_SESSIONS = 100


def _load_env_file(path: Path) -> dict[str, str]:
    """Minimal stdlib .env parser (KEY=VALUE, ignores blanks/comments)."""
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def _get_setting(key: str, env_path: Path) -> str:
    """Read setting from non-empty env var, falling back to config/.env."""
    env_val = os.getenv(key, "").strip()
    if env_val:
        return env_val
    return _load_env_file(env_path).get(key, "").strip()


def _login_page(error: str = "", configured: bool = True) -> str:
    notice = ""
    if not configured:
        notice = (
            '<div class="err">Dashboard login is not configured. Set '
            "<code>DASHBOARD_USERNAME</code> and <code>DASHBOARD_PASSWORD</code> "
            "in <code>config/.env</code>.</div>"
        )
    elif error:
        notice = f'<div class="err">{html.escape(error)}</div>'

    disabled = "" if configured else "disabled"
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Login — AI Crypto Fast Scalper</title>
  <style>
    :root {{ color-scheme: dark; }}
    body {{
      font-family: system-ui, -apple-system, sans-serif;
      margin: 0; min-height: 100vh; display: flex;
      align-items: center; justify-content: center;
      background: #0f172a; color: #e2e8f0;
    }}
    .card {{
      width: 100%; max-width: 360px; background: #1e293b;
      border: 1px solid #334155; border-radius: 10px; padding: 24px;
      box-sizing: border-box;
    }}
    h1 {{ font-size: 1.15rem; margin: 0 0 6px; }}
    p {{ font-size: 0.85rem; color: #94a3b8; margin: 0 0 16px; }}
    label {{ display: block; font-size: 0.8rem; color: #cbd5e1; margin-bottom: 4px; }}
    input {{
      width: 100%; box-sizing: border-box; padding: 9px 10px; margin-bottom: 12px;
      border: 1px solid #475569; border-radius: 6px;
      background: #0f172a; color: #e2e8f0; font-size: 0.95rem;
    }}
    button {{
      width: 100%; padding: 10px; border: none; border-radius: 6px;
      background: #2563eb; color: #fff; font-weight: 600; cursor: pointer;
    }}
    button:disabled {{ background: #475569; cursor: not-allowed; }}
    .err {{
      background: #7f1d1d; border: 1px solid #b91c1c; color: #fecaca;
      border-radius: 6px; padding: 8px 10px; font-size: 0.82rem; margin-bottom: 12px;
    }}
  </style>
</head>
<body>
  <form class="card" method="post" action="/login" autocomplete="off">
    <h1>AI Crypto Fast Scalper</h1>
    <p>Sign in to access the local dashboard &amp; control plane.</p>
    {notice}
    <label for="username">Username</label>
    <input id="username" name="username" type="text" required autofocus {disabled} />
    <label for="password">Password</label>
    <input id="password" name="password" type="password" required {disabled} />
    <button type="submit" {disabled}>Sign In</button>
  </form>
</body>
</html>"""


def create_app(env_path: Path | None = None) -> FastAPI:
    resolved_env_path = env_path if env_path is not None else DEFAULT_ENV_PATH
    sessions: dict[str, float] = {}

    def _auth_headers() -> dict[str, str]:
        token = _get_setting("CONTROL_API_TOKEN", resolved_env_path)
        if not token:
            return {}
        return {"Authorization": f"Bearer {token}"}

    def _credentials() -> tuple[str, str]:
        user = _get_setting("DASHBOARD_USERNAME", resolved_env_path)
        pwd = _get_setting("DASHBOARD_PASSWORD", resolved_env_path)
        return user, pwd

    def _prune_sessions(now: float) -> None:
        expired = [k for k, exp in sessions.items() if exp <= now]
        for k in expired:
            sessions.pop(k, None)
        while len(sessions) >= MAX_SESSIONS:
            oldest_key = min(sessions, key=lambda k: sessions[k])
            sessions.pop(oldest_key, None)

    def _is_authenticated(request: Request) -> bool:
        sid = request.cookies.get(SESSION_COOKIE, "")
        if not sid:
            return False
        now = time.time()
        exp = sessions.get(sid)
        if exp is None or exp <= now:
            sessions.pop(sid, None)
            return False
        return True

    def _require_api_auth(request: Request) -> None:
        user, pwd = _credentials()
        if not user or not pwd:
            raise HTTPException(
                status_code=503,
                detail=(
                    "dashboard auth is not configured: set DASHBOARD_USERNAME "
                    "and DASHBOARD_PASSWORD in config/.env"
                ),
            )
        if not _is_authenticated(request):
            raise HTTPException(status_code=401, detail="authentication required")

    app = FastAPI(title="AI Crypto Fast Scalper Dashboard", version="0.1.0")
    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        # Intentionally unauthenticated for Docker HEALTHCHECK.
        return {"status": "ok"}

    @app.get("/login")
    async def login_form(request: Request) -> Response:
        user, pwd = _credentials()
        configured = bool(user and pwd)
        if configured and _is_authenticated(request):
            return RedirectResponse(url="/", status_code=303)
        return HTMLResponse(_login_page(configured=configured), status_code=200)

    @app.post("/login")
    async def login_submit(request: Request) -> Response:
        user, pwd = _credentials()
        if not user or not pwd:
            return HTMLResponse(_login_page(configured=False), status_code=503)

        body_bytes = await request.body()
        form = parse_qs(body_bytes.decode("utf-8", errors="replace"), keep_blank_values=True)
        in_user = (form.get("username") or [""])[0]
        in_pwd = (form.get("password") or [""])[0]

        user_ok = hmac.compare_digest(in_user.encode("utf-8"), user.encode("utf-8"))
        pwd_ok = hmac.compare_digest(in_pwd.encode("utf-8"), pwd.encode("utf-8"))
        if not (user_ok and pwd_ok):
            return HTMLResponse(
                _login_page(error="Invalid username or password.", configured=True),
                status_code=401,
            )

        now = time.time()
        _prune_sessions(now)
        sid = secrets.token_urlsafe(32)
        sessions[sid] = now + SESSION_TTL_SECONDS
        resp = RedirectResponse(url="/", status_code=303)
        resp.set_cookie(
            key=SESSION_COOKIE,
            value=sid,
            httponly=True,
            samesite="lax",
            max_age=SESSION_TTL_SECONDS,
            path="/",
        )
        return resp

    @app.post("/logout")
    async def logout(request: Request) -> RedirectResponse:
        sid = request.cookies.get(SESSION_COOKIE, "")
        if sid:
            sessions.pop(sid, None)
        resp = RedirectResponse(url="/login", status_code=303)
        resp.delete_cookie(key=SESSION_COOKIE, path="/")
        return resp

    @app.get("/")
    async def index(request: Request) -> Response:
        user, pwd = _credentials()
        if not user or not pwd:
            return HTMLResponse(_login_page(configured=False), status_code=503)
        if not _is_authenticated(request):
            return RedirectResponse(url="/login", status_code=303)
        return FileResponse(str(STATIC_DIR / "index.html"))

    @app.get("/api/status")
    async def api_status(request: Request) -> JSONResponse:
        _require_api_auth(request)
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
    async def api_metrics(request: Request) -> PlainTextResponse:
        _require_api_auth(request)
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
    async def api_control(
        action: str, request: Request, payload: dict[str, Any] | None = None
    ) -> JSONResponse:
        _require_api_auth(request)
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
    async def api_replay(request: Request) -> JSONResponse:
        _require_api_auth(request)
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
