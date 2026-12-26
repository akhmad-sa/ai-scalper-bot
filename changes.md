# changes.md — Catatan Investigasi & Perubahan

## 2026-12-26 — Investigasi `GET /api/status` `503 Service Unavailable` pada `scalper-live`

### Gejala
Pada log Docker kontainer `scalper-live` setelah pengguna berhasil login ke dashboard:
```text
INFO:     172.22.0.1:40836 - "GET /api/status HTTP/1.1" 503 Service Unavailable
```
Selain itu:
- `docker ps` menunjukkan kontainer `scalper-live` berstatus **`Up ... (unhealthy)`**.
- Login dashboard sendiri (`GET /login`, `POST /login -> 303`, `GET / -> 200`, `GET /api/replay -> 200`) **berhasil**, namun setiap polling `GET /api/status` dan tombol aksi `POST /api/control/start` mengembalikan **`503 Service Unavailable`**.

---

### Bukti Verifikasi Langsung

1. **Test Login Dashboard (`ui/tests/test_ui_api.py`):**
   Dijalankan via `python:3.12-slim` (`PYTHONPATH=/work pytest -v ui/tests`):
   - `test_fail_closed_when_dashboard_credentials_missing`: **PASSED**
   - `test_unauthenticated_requests_are_blocked`: **PASSED**
   - `test_login_logout_flow_and_authenticated_routes`: **PASSED**
   - Total: **`3 passed, 1 warning in 1.38s`**.

2. **Keberadaan Variabel di `config/.env` (tanpa mencetak nilai rahasia):**
   - `CONTROL_API_TOKEN`: `present=True, non_empty=True`
   - `DASHBOARD_USERNAME`: `present=True, non_empty=True`
   - `DASHBOARD_PASSWORD`: `present=True, non_empty=True`
   - `TRADING_MODE`: `present=True, non_empty=True`

3. **Status Healthcheck & Log Startup `scalper-live`:**
   - `docker inspect --format '{{json .State.Health}}' scalper-live`:
     - `Status`: `"unhealthy"`, `FailingStreak`: `43`
     - `Output`: `curl: (7) Failed to connect to 127.0.0.1 port 8080 after 0 ms: Could not connect to server`
   - `docker logs scalper-live` (baris startup):
     ```text
     control server failed: CONTROL_API_TOKEN must be set (fail-closed) when running --serve
     INFO spawned: 'scalper-engine' with pid 6
     WARN exited: scalper-engine (exit status 1; not expected)
     ...
     INFO gave up: scalper-engine entered FATAL state, too many start retries too quickly
     ```
     Sementara `scalper-ui` (`uvicorn ui.app:app --host 0.0.0.0 --port 8000`) masuk status `RUNNING`, berhasil login (`POST /login -> 303`, `GET / -> 200`, `GET /api/replay -> 200`), lalu mengembalikan `503 Service Unavailable` saat mengakses `/api/status` dan `/api/control/start`.

---

### Akar Masalah (Root Cause)

Terjadi ketidaksinkronan penanganan **environment variable kosong (`""`)** antara `docker-compose.yml`, `engine/src/main.rs` (`scalper-engine`), dan `ui/app.py` (`scalper-ui`):

1. **`docker-compose.yml` (baris 20–24) menyuntikkan env var string kosong saat variabel tidak diekspor di shell host:**
   ```yaml
   CONTROL_API_TOKEN: "${CONTROL_API_TOKEN:-}"
   DASHBOARD_USERNAME: "${DASHBOARD_USERNAME:-}"
   DASHBOARD_PASSWORD: "${DASHBOARD_PASSWORD:-}"
   TELEGRAM_BOT_TOKEN: "${TELEGRAM_BOT_TOKEN:-}"
   TELEGRAM_ALLOWED_CHAT_IDS: "${TELEGRAM_ALLOWED_CHAT_IDS:-}"
   ```
   Ketika `docker compose up -d` dijalankan tanpa mengekspor `CONTROL_API_TOKEN` di environment shell host (mengandalkan `config/.env` yang di-mount ke `/app/config/.env`), Docker Compose tetap menetapkan `CONTROL_API_TOKEN=""` di dalam proses kontainer.

2. **`engine/src/main.rs` (baris 303–312) memakai `dotenvy::from_path(&env_path)` yang tidak menimpa env var yang sudah ada (termasuk `""`):**
   ```rust
   let env_path = args.config_dir.join(".env");
   if env_path.exists() {
       let _ = dotenvy::from_path(&env_path);
   }
   let token = env::var("CONTROL_API_TOKEN")
       .ok()
       .filter(|v| !v.trim().is_empty())
       .ok_or_else(|| "CONTROL_API_TOKEN must be set (fail-closed) when running --serve".to_string())?;
   ```
   Karena `CONTROL_API_TOKEN` sudah terdefinisi di environment proses sebagai `""`, `dotenvy::from_path` **melewati** nilai `CONTROL_API_TOKEN` dari `/app/config/.env` (berlaku juga untuk `TELEGRAM_BOT_TOKEN` dan `TELEGRAM_ALLOWED_CHAT_IDS`). Akibatnya `scalper-engine` selalu gagal dengan error fail-closed dan dihentikan permanen oleh `supervisord` (`FATAL`).

3. **Mengapa login dashboard berhasil tetapi `/api/status` mengembalikan `503`:**
   - Di `ui/app.py` (baris 62–67), `_get_setting()` memeriksa `if env_val:` (hanya memakai env var bila **non-kosong**) dan fallback membaca `/app/config/.env`. Karena itu `DASHBOARD_USERNAME` dan `DASHBOARD_PASSWORD` tetap terbaca dan proses login berjalan normal.
   - Namun saat browser memanggil `GET /api/status` (baris 249–256), `ui/app.py` melakukan proxy ke Control Plane Rust di `http://127.0.0.1:8080/status`. Karena `scalper-engine` sudah mati (`FATAL`), `httpx.AsyncClient.get(...)` gagal konek (`httpx.HTTPError`), sehingga `ui/app.py` mengembalikan **`HTTP 503 Service Unavailable`** (`control plane unreachable: ...`).
   - Dampak sekunder: `HEALTHCHECK` di `docker/Dockerfile.live` (`curl -fsS http://127.0.0.1:8080/healthz && ...`) gagal terus-menerus sehingga kontainer berstatus `unhealthy`.

---

### Perbaikan yang Diterapkan & Bukti Verifikasi (2026-12-26 — **SELESAI**)

1. **`engine/src/main.rs`:**
   - Menambahkan helper `load_dotenv_map` (via `dotenvy::from_path_iter`) dan `resolve_setting` sehingga env var proses yang kosong/whitespace (`""`) fallback membaca nilai non-kosong dari `args.config_dir.join(".env")` (selaras dengan `_get_setting` di `ui/app.py`), sekaligus tetap fail-closed bila keduanya kosong.
   - Menambahkan unit test regresi `tests::empty_process_env_falls_back_to_dotenv_file`.
2. **`docker-compose.yml`:**
   - Mengubah `environment:` ke list syntax (`- CONTROL_API_TOKEN`, `- DASHBOARD_USERNAME`, `- DASHBOARD_PASSWORD`, `- TELEGRAM_BOT_TOKEN`, `- TELEGRAM_ALLOWED_CHAT_IDS`) agar Docker Compose hanya meneruskan variabel bila diset di shell host dan tidak menyuntikkan string kosong `""`.
3. **`ui/tests/test_ui_api.py`:**
   - Menambahkan `test_api_status_proxy_unreachable_and_ok` yang memverifikasi `GET /api/status` mengembalikan `503` saat Control Plane unreachable dan `200` dengan header `Authorization: Bearer <token>` dari `config/.env` saat Control Plane aktif.
4. **Hasil Verifikasi Nyata:**
   - `docker compose config --quiet`: `COMPOSE_CONFIG_EXIT=0`
   - Rust (`scalper-rust:latest`): `cargo fmt --all -- --check` LULUS, `cargo clippy --all-targets -- -D warnings` LULUS, `cargo test --all-targets` **`28 passed; 0 failed`** (`13 lib + 1 main + 4 auth_and_guard + 6 chaos_execution + 1 control_api + 2 exchange_filters + 1 golden_parity`).
   - Python UI (`python:3.12-slim`): `ruff check --config research/pyproject.toml ui` (`All checks passed!`), `ruff format --config research/pyproject.toml --check ui` (`2 files already formatted`), `PYTHONPATH=/work pytest -v ui/tests` **`4 passed`**.
   - Container live (`docker compose up -d --build`):
     - `scalper-live`: **`Up ... (healthy)`** (`127.0.0.1:8080->8080/tcp, 127.0.0.1:8008->8000/tcp`).
     - Log startup: `CONTROL PLANE READY | bind=http://0.0.0.0:8080 | mode=paper | sqlite_wal=/app/data/state.db`, `scalper-engine entered RUNNING state`, `scalper-ui entered RUNNING state`.
     - Probe HTTP nyata: `/healthz -> 200`, `/api/status` tanpa login `-> 401`, `POST /login -> 303 /`, `GET /api/status` terautentikasi `-> 200` (payload berisi `assets`, `bar_timeframe`, `config_generation`, `heartbeat_ms`, `killed`, `margin_mode`, `mode`, `models_generation`, `position_mode`, `reload_count`, `running`, `started_at_ms`, `telemetry`).
