# PROGRESS.md — AI Crypto Fast Scalper

Terakhir diperbarui: `2026-12-26`
Fase aktif: **P9 — Tooling & dokumentasi selesai (siap Shadow Run 2–4 minggu; mode tetap `paper` / `P5 = NO-GO`)**
Mode default: **`paper`** (testnet/demo saja; akun riil dilarang)

> Sumber kebenaran spesifikasi: [DRP.md](file:///c:/Users/FUJITSU/Documents/VPS_klopi/opt/scalper-bot/docs/DRP.md)
> Keputusan MVP & deviasi yang disetujui: [DECISIONS.md](file:///c:/Users/FUJITSU/Documents/VPS_klopi/opt/scalper-bot/docs/DECISIONS.md)
> Celah/kontradiksi DRP: [GAPS.md](file:///c:/Users/FUJITSU/Documents/VPS_klopi/opt/scalper-bot/docs/GAPS.md)
> Verifikasi API bursa: [EXCHANGE_NOTES.md](file:///c:/Users/FUJITSU/Documents/VPS_klopi/opt/scalper-bot/docs/EXCHANGE_NOTES.md)

---

## Ringkasan Status Fase (P0–P9)

| Fase | Nama | Pemetaan DRP 8 | Status | Gate |
| :--- | :--- | :--- | :--- | :--- |
| **P0** | Orientasi & audit DRP (tanpa kode) | Pra-Fase 1 | `[x]` Selesai | User menyetujui `GAPS.md` dan keputusan utama (`D-004`, `D-015`–`D-020`, `D-024`) |
| **P1** | Fondasi monorepo & konfigurasi | Fase 1 | `[x]` Selesai | Tidak ada secret di riwayat git; build & test Rust/Python lulus |
| **P2** | Recorder data (QuestDB + Parquet) | Fase 1 | `[x]` Selesai (opsional: lanjutkan rekaman 24 jam di VPS) | Recorder berjalan stabil + laporan gap + data historis publik siap dipakai |
| **P3** | Feature library & backtester | Fase 2 | `[x]` Selesai | Laporan baseline dibaca user (termasuk porsi fee vs gross PnL) |
| **P4** | Training model & ekspor ONNX | Fase 3 | `[x]` Selesai | Output ONNX cocok model asli (`<= 1e-5`) & laporan OOS per window tersedia |
| **P5** | Gerbang GO / NO-GO (holdout final) | Pra-Fase 4 | `[x]` Selesai (**`NO-GO`**) | `docs/GO_NOGO.md` terbit; holdout `2026-11-13..30` terpakai (no-tuning); dilarang ke modal riil |
| **P6** | Engine inti Rust (mode paper) | Fase 4 | `[x]` Selesai | Paritas Rust vs Python (`2.183e-11`) & benchmark nyata (`p99 = 0.976 ms < 7 ms`) |
| **P7** | Eksekusi testnet, risk & kill-switch | Fase 4 | `[x]` Selesai | Seluruh 6 chaos test lulus; allowlist demo/testnet aktif |
| **P8** | Control Plane, dashboard & Docker | Fase 4 | `[x]` Selesai | `docker compose up` bersih jalan mode paper (`healthy`); semua endpoint & `401` teruji; isolasi image bersih |
| **P9** | Shadow run 2–4 minggu | Fase 5 | `[x]` Tooling siap (run 2–4 minggu ongoing) | Tooling laporan harian, `DEPLOY.md`, `PRELIVE_CHECKLIST.md` siap; keputusan live hanya oleh user |

---

## Checklist Detail per Fase

### P0 — Orientasi & Audit DRP (tanpa kode)
- [x] Membaca penuh `AGENTS.md` dan `docs/DRP.md`.
- [x] Membuat `docs/PROGRESS.md` (checklist P1–P9 + kriteria selesai).
- [x] Membuat `docs/DECISIONS.md` (keputusan MVP dari `AGENTS.md`).
- [x] Membuat `docs/GAPS.md` (kontradiksi, asumsi, dan hal belum dispesifikasi + usulan solusi).
- [x] Membuat `docs/EXCHANGE_NOTES.md` (verifikasi dokumentasi resmi Binance USDⓈ-M Futures).
- [x] Memeriksa tool yang terpasang di mesin lokal (Rust, Python, Docker, Git).
- [x] User menjawab pertanyaan utama P0 dan keputusan dicatat di `docs/DECISIONS.md` (`D-004`, `D-015`–`D-020`) serta `docs/GAPS.md`.
- [x] Persetujuan usulan teknis tersisa di `docs/GAPS.md` (`D-024`). Item spesifik P2/P7 (SL, `Ed25519`/`HMAC`, OI polling) ditunda sesuai arahan user sampai sebelum fase terkait dimulai.

**Kriteria selesai P0:** Keempat dokumen tersedia, tidak ada kode ditulis, user menyetujui `GAPS.md` dan menjawab pertanyaan penghambat.

---

### P1 — Fondasi Monorepo & Konfigurasi
- [x] Inisialisasi struktur monorepo sesuai DRP 2.2 (`config/`, `engine/`, `research/`, `models/{active,archive}/`, `ui/`, `data/`, `docker/`).
- [x] Inisialisasi Git (`git init`), buat `.gitignore` (blokir `config/.env`, `data/`, artefak model besar, dll.), `config/.env.example`, dan `README.md`.
- [x] Buat `config/assets.yaml` (`BTCUSDT` dan `ETHUSDT` aktif untuk uji multi-asset, `SOLUSDT` nonaktif), `config/strategies.yaml` (default basis bar `1m`, dapat dikonfigurasi), `config/risk.yaml`, `config/logging.yaml`.
- [x] Buat skema validasi config yang identik di Rust (`engine/src/config.rs`) dan Python (`research/src/scalper_research/config.py`) — config tidak valid = gagal start dengan pesan jelas, unknown field ditolak.
- [x] **Wajib:** Berikan komentar eksplisit pada setiap parameter di seluruh file konfigurasi (arti, satuan, default, opsi valid, dampak).
- [x] Cantumkan konfigurasi mode posisi (`position_mode`: `one_way` / `hedge`, default `one_way` / `positionSide=BOTH`) dan mode margin (`margin_mode`: `cross` / `isolated`, default `cross`) yang dapat diubah via config.
- [x] Nilai awal `risk.yaml` (disetujui user D-016): risiko per trade `0.25%` ekuitas, daily max drawdown `2%`, cooldown `30 menit` setelah `3` loss beruntun, slippage cap `5 bps`, *Fractional Kelly* nonaktif.
- [x] Siapkan CI/tooling lint & test (`.github/workflows/ci.yml`: `cargo fmt`, `cargo clippy -- -D warnings`, `cargo test`, `ruff`, `pytest`).
- [x] **Verifikasi penuh (via Docker `rust:1-slim` & `python:3.12-slim`, identik dengan CI):**
  - `cargo fmt --all -- --check`: LULUS.
  - `cargo clippy --all-targets -- -D warnings`: LULUS (0 warning, `unwrap_used`/`expect_used`/`panic` deny).
  - `cargo test --all-targets`: `7 passed; 0 failed`.
  - `cargo run -- --config-dir ../config`: `config OK | mode=paper | position_mode=OneWay | margin_mode=Cross | bar_timeframe=M1 | active_assets=["BTCUSDT", "ETHUSDT"]`.
  - `ruff check .`: `All checks passed!`.
  - `ruff format --check .`: `4 files already formatted`.
  - `pytest -v`: `7 passed in 1.13s`.

**Kriteria selesai P1:**
- Build dan test lulus di Rust & Python.
- Unit test membuktikan config yang tidak valid ditolak saat start.
- `config/.env` tidak terlacak git dan tidak ada secret di riwayat git.

---

### P2 — Recorder Data (Jalankan Sedini Mungkin)
- [x] Bangun `research/data_pipeline` untuk merekam **L2 diff depth (20 level)**, **`aggTrade`**, **mark price / funding rate**, dan **open interest (polling REST)** untuk seluruh simbol `enabled: true` di `config/assets.yaml` (`BTCUSDT` dan `ETHUSDT`, mengikuti D-004).
- [x] Gunakan routed base path WebSocket terbaru (`/public` dan `/market`) dan catat skema payload resmi di `docs/EXCHANGE_NOTES.md` (`2026-12-25`).
- [x] Simpan `exchange_ts_ms`, `transaction_ts_ms`, dan `local_recv_ts_ns` ke arsip **Parquet** (atomic write `.tmp` → `.parquet`, kompresi `zstd`) serta **QuestDB** opsional (Docker Compose profile `questdb`).
- [x] Jaga integritas order book lokal: snapshot REST `GET /fapi/v1/depth?limit=1000` + diff depth WS dengan validasi `U`/`u`/`pu == prev_u`; resync otomatis saat ada gap.
- [x] Implementasikan auto-reconnect (termasuk rotasi proaktif 23 jam sebelum batas 24 jam WS), laporan gap (`gaps_YYYY-MM-DD.jsonl` + `summary_YYYY-MM-DD.json`), dan pemantauan ruang disk (`warn 20%`, `pause 10%`).
- [x] Pisahkan `docker/Dockerfile.research` dan `docker/docker-compose.research.yml` dari kontainer engine live.
- [x] Unduh data historis publik (`klines` `1m`, `aggTrades`, `fundingRate`) dari `data.binance.vision` dengan verifikasi SHA-256 (26 file, 0 missing).
- [x] **Verifikasi P2:**
  - `ruff format --check .`: `15 files already formatted`.
  - `ruff check .`: `All checks passed!`.
  - `pytest -v`: `20 passed in 3.37s`.
  - `docker compose -f docker/docker-compose.research.yml config --quiet`: OK; image `docker-recorder:latest` built.
  - Smoke test live 40s (`BTCUSDT` & `ETHUSDT`): `1,515 rows` tersimpan di 4 stream Parquet, `crossed=0`, `seq_breaks=0`, `total_events=0` di `summary_2026-12-25.json`.
  - Container `scalper-recorder` berjalan di background (`Up`, `restart: unless-stopped`).
- [ ] **Opsional (ongoing di VPS):** Biarkan recorder terus berjalan >= 24 jam untuk dataset L2 riset P3/P4 (perhatikan ruang disk lokal bebas `16.69%`, di bawah batas peringatan `20%`).

---

### P3 — Feature Library & Backtester
- [x] Kunci spesifikasi fitur di `docs/FEATURE_SPEC.md` (`v1.0`, `f64`, warm-up, fallback proxy, holdout lock `>= 2026-11-13 UTC`).
- [x] Implementasikan seluruh feature set DRP 4.1 (Trend & Reversal, 32 fitur/flag) secara **inkremental** & bebas look-ahead bias di `research/src/scalper_research/backtest/features.py`, lengkap dengan fallback proxy volume/taker delta (`is_l2_proxy=1.0`, `is_oi_proxy=1.0`).
- [x] Bangun event-driven backtester di `research/src/scalper_research/backtest/engine.py` (Python + Polars) dengan:
  - Maker/taker fee (VIP 0 default: `2.0` / `5.0` bps, BNB discount opsional).
  - Funding rate dinamis membaca `funding_interval_hours` per simbol.
  - Simulasi antrean *limit order* (*queue position*) konservatif.
  - Dynamic slippage & latensi order yang dapat diatur (termasuk multiplier `2x` stress test).
  - Risk check selaras `config/risk.yaml` (ATR sizing, daily max DD, cooldown, max notional).
- [x] Implementasikan walk-forward rolling pada 8 window OOS (4 label rezim DRP) dengan **purge/embargo** (`15 + 60 = 75` bar) dan hard guard **holdout final** (`>= 2026-11-13 UTC`).
- [x] Hitung seluruh metrik DRP 4.2 + jumlah trade + PnL bersih + porsi fee terhadap gross PnL/gross profit (`metrics.py`).
- [x] Bangun baseline rule-based tanpa AI (`baseline.py`) dan jalankan pada *research pool* (`2026-09-01 .. 2026-11-12 UTC`) → laporan tersimpan di `data/reports/p3_baseline_report.{md,json}`.
- [x] **Verifikasi P3:**
  - `ruff format --check .`: `27 files already formatted`.
  - `ruff check .`: `All checks passed!`.
  - `pytest -v`: `31 passed in 3.32s` (termasuk anti look-ahead mutation test, rekonsiliasi manual fee/funding `8h` & `4h`, queue position, stress `2x`, holdout guard, purge/embargo, dan determinisme).
- [ ] **Gate P3:** User membaca laporan baseline (terutama porsi fee `202%–292%` terhadap gross profit) sebelum lanjut ke **P4**.

---

### P4 — Training Model & Ekspor ONNX
- [x] Bangun pipeline `research/training` & `research/export` untuk **LightGBM**:
  - Model *Follow the Trend* (`trend.onnx` + `trend.meta.json`)
  - Model *Reversal* (`reversal.onnx` + `reversal.meta.json`)
  - Model *Regime Detector* (`regime.onnx` + `regime.meta.json`)
  - *TCN tidak dilatih sesuai arahan (prioritas LightGBM dulu).*
- [x] Gunakan skema labeling **triple-barrier** yang memperhitungkan fee & slippage (`Trend: 12.0 bps`, `Reversal: 8.0 bps`, `max_hold: 30 bars`).
- [x] Kalibrasi probabilitas (*temperature scaling*) dan pilih threshold `P*` dari data **validasi** (split kronologis `train 75%` + purge/embargo `90` bar + `val 25%`, bukan OOS/holdout).
- [x] Ekspor ke `models/active/{trend,reversal,regime}.onnx` (`zipmap=False`, opset `15`) beserta `*.meta.json` (urutan fitur, scaler, kalibrasi, threshold, SHA-256, rentang data, `training_proxy_mode`).
- [x] **Verifikasi P4 (`scalper-ml:latest`):**
  - `ruff check .`: `All checks passed!`.
  - `ruff format --check .`: `37 files already formatted`.
  - `pytest -v`: `36 passed, 1 warning in 6.74s` (termasuk `test_labels_triple_barrier.py`, `test_calibration.py`, `test_onnx_parity.py`).
  - Parity LightGBM ↔ ONNX: `trend = 1.98e-07`, `reversal = 3.01e-07`, `regime = 3.30e-07` (semua jauh di bawah `1e-5`).
  - Laporan OOS per window tersimpan di `data/reports/p4_training_report.{md,json}` (holdout `>= 2026-11-13 UTC` tetap terkunci).
  - *Catatan jujur:* OOS saat ini masih negatif (`BTCUSDT auto`: `PF=0.407`, Net `-$546.48`; `ETHUSDT trend`: `PF=0.233`, Net `-$164.21`) pada data proxy (`is_l2_proxy=1.0`, `is_oi_proxy=1.0`).

---

### P5 — Gerbang GO / NO-GO
- [x] Jalankan evaluasi final pada **holdout** (`2026-11-13 .. 2026-11-30 UTC`) tepat **satu kali** memakai model ONNX aktif (`run_holdout_eval.py --confirm-one-shot-holdout`) tanpa retraining atau tuning.
- [x] Tulis `docs/GO_NOGO.md` dengan angka asli per window dan checklist D-017 tanpa melonggarkan kriteria.
- [x] **Keputusan tegas: `NO-GO`** (4/5 kriteria gagal pada `BTCUSDT`, `ETHUSDT`, dan Portofolio gabungan):
  - Expectancy bersih: `-$0.6258` (`-11.07 bps`) [GAGAL, syarat `> 0`]
  - Profit Factor: `0.234` [GAGAL, syarat `>= 1.2`]
  - Max Drawdown: `0.24%` [LULUS, syarat `<= 10%`]
  - Trade OOS: `38` (`BTC=4`, `ETH=34`) [GAGAL, syarat `>= 300`]
  - Stress `2x` slippage & latensi: Net `-$23.48` / Exp `-$0.6180` [GAGAL, syarat `> 0`]
- [ ] Siklus riset ulang (P3/P4 baru dengan data L2/OI asli + holdout baru). Sementara itu P6–P8 boleh dilanjutkan untuk uji teknis `paper`/testnet.

---

### P6 — Engine Inti Rust (Mode Paper)
- [x] Implementasikan modul `engine/src/`: `connectors/` (`ExchangeAdapter` trait + Binance USDⓈ-M routed `/public` & `/market` + placeholder `mt5_bridge.rs`), `ring_buffer/`, `features/` (port 1:1 `FEATURE_SPEC.md v1.0`), `inference/` (`ort` + validasi SHA-256 `*.meta.json` + temperature scaling), `oms/` (papertrade simulator dengan queue position & dynamic slippage), `risk/`, `logging.rs` (async bounded channel), `metrics.rs` (histogram bebas alokasi `p50`/`p95`/`p99`).
- [x] Standar hot path: tanpa blocking I/O, `[lints.clippy]` menolak `unwrap_used`/`expect_used`/`panic`, log asinkron non-blocking (`dropped_logs = 0`).
- [x] Pembulatan harga & kuantitas presisi sesuai `PRICE_FILTER` (`tickSize`), `LOT_SIZE` (`stepSize`), dan `MIN_NOTIONAL` (`oms/exchange_filters.rs`).
- [x] Blokir entry baru bila order book tidak sinkron, data basi, WS putus, `extreme_volatility` (`D-024`), daily DD tersentuh, cooldown aktif, spread lebar, atau batas notional terlewati.
- [x] **Verifikasi P6 (`scalper-rust:latest`):**
  - `cargo fmt --all -- --check`: LULUS.
  - `cargo clippy --all-targets -- -D warnings`: LULUS (0 warning).
  - `cargo test --all-targets`: **`15 passed; 0 failed`** (`12 unit + 2 exchange_filters + 1 golden_parity`).
  - Golden test parity (`golden_features_v1.json`, `200` bar, `15` sinyal): **`max_abs_diff = 2.183e-11`**, **15/15 sinyal identik dengan Python**.
  - Replay latency (`--release`, 200 bar + 3 model ONNX): `parse p99 = 34.0 µs`, `features p99 = 4.0 µs`, `ort_x3 p99 = 962.0 µs`, `risk+ser p99 = < 1 µs` (`max = 19.8 µs`), **`TOTAL p99 = 976.0 µs` (`0.976 ms`, target `< 7 ms`)**.
  - Criterion (`--bench hot_path_bench`): `parse = 4.46 µs`, `features = 0.69 µs`, `ort_x3 = 92.81 µs`, `risk+ser = 2.80 µs`.
  - Live-paper WS smoke (`8s`, Binance `/market` routed): `parsed = 290`, `p50 = 20.0 µs`, `p95 = 52.0 µs`, `p99 = 74.0 µs`.
- [ ] *Catatan minor P7/P8:* tambahkan penutupan eksplisit `ws.close(None)` agar proses `--live-paper` keluar seketika tanpa menunggu drop task background.

---

### P7 — Eksekusi Testnet, Risk & Kill-Switch
- [x] Tambahkan lapisan eksekusi **Binance Demo/Testnet** dengan allowlist host ketat (`connectors/auth.rs`: menolak host produksi `fapi.binance.com` / `ws-fapi.binance.com`, tidak pernah mencetak/me-log API key/secret, membaca hanya dari `config/.env`).
- [x] WebSocket Order API (`connectors/ws_api.rs`): `order.place`, `algoOrder.place` (`STOP_MARKET`, `quantity` + **`reduceOnly=true`**, `triggerPrice` string sesuai D-021), `algoOrder.cancel`, `session.logon` (`Ed25519` + `HMAC-SHA256` per D-022), `OrderRateLimiter` (`<= max_order_rate_per_10s`).
- [x] User Data Stream `/private` (`connectors/user_stream.rs`): parsing `ORDER_TRADE_UPDATE`, `ALGO_UPDATE`, `ACCOUNT_UPDATE`.
- [x] State machine order idempoten (`oms/state_machine.rs`): `clientOrderId`/`clientAlgoId` deterministik, partial fill, `-5022` reject, auto-chase `GTX` terbatas, dan state `Unknown`.
- [x] Persistensi **SQLite WAL** (`oms/journal.rs`, `data/state.db`) untuk crash recovery.
- [x] Rekonsiliasi start & reconnect + emergency kill-all (`oms/reconcile.rs`): posisi tanpa stop segera diberi stop; bila stop gagal dipasang → segera ditutup darurat `reduceOnly=true`.
- [x] Fix graceful `ws.close(None)` di `--live-paper`. Mode default tetap **`paper`**.
- [x] **Verifikasi P7 (`scalper-rust:latest`):**
  - `cargo fmt --all -- --check`: LULUS.
  - `cargo clippy --all-targets -- -D warnings`: LULUS (0 warning).
  - `cargo test --all-targets`: **`25 passed; 0 failed`** (`12 unit + 4 auth_and_guard + 6 chaos_execution + 2 exchange_filters + 1 golden_parity`).
  - Seluruh 6 chaos test lulus: disconnect mid-order (`Unknown` + reconcile no duplicate), stop gagal dipasang (emergency close), crash recovery SQLite WAL, partial fill + `-5022` bounded auto-chase, emergency kill multi-asset, dan risk guardrails (`2%` DD, cooldown `3`/`30m`, ATR sizing, Kelly off).
- [ ] *Catatan uji jaringan testnet nyata:* dijalankan manual oleh user setelah mengisi kredensial Demo/Testnet di `config/.env` (dan verifikasi field `triggerPrice` vs `stopPrice` terhadap respons testnet aktual).

---

### P8 — Control Plane, Dashboard & Docker
- [x] Implementasikan Control Plane API (`engine/src/control/mod.rs`, `state.rs`, `reload.rs`): `/healthz` (minimal Docker healthcheck), `/start`, `/stop`, `/kill`, `/reload`, `/status`, `/metrics` (Prometheus), `/debug` dengan **Bearer Token** constant-time (`subtle::ConstantTimeEq`), fail-closed bila `CONTROL_API_TOKEN` kosong, dan bind host ke `127.0.0.1`.
- [x] Integrasikan kontrol Telegram (`engine/src/control/telegram.rs`) dengan whitelist `chat_id`.
- [x] Implementasikan hot reload atomik untuk config YAML dan model `.onnx` (validasi penuh + SHA-256 + dummy inference di luar write lock; config/model invalid ditolak `422` dan versi lama tetap aktif).
- [x] Bangun dashboard lokal ringan (`ui/app.py`, `ui/static/index.html`, `ui/requirements.txt`): status aset, PnL, latensi `p50`/`p95`/`p99`, fill ratio, kontrol (token tetap server-side), **Interactive Trade Replay** (Lightweight Charts 4.2.1), serta **proteksi login user/pass** (`DASHBOARD_USERNAME` & `DASHBOARD_PASSWORD` dari `config/.env`, constant-time `hmac.compare_digest`, cookie `HttpOnly` `SameSite=Lax`, fail-closed `503` bila kosong, `401` untuk `/api/*`, `/healthz` tetap publik untuk Docker healthcheck).
- [x] Kemas dalam **1 kontainer live** multi-stage (`docker/Dockerfile.live`, `docker/supervisord.conf`, `docker-compose.yml` dengan default port dashboard `8008` agar tidak bentrok dengan layanan lokal di `8000`), SQLite WAL di volume `./data`, healthcheck, ukuran image **`346MB`**, panduan deploy AWS Tokyo (`docs/DEPLOY_AWS_TOKYO.md`).
- [x] Fix bug shutdown deadlock yang tertangkap saat uji fail-closed (`engine/src/logging.rs` & `engine/src/main.rs`): `stderr` dikunci per baris agar `eprintln!` tidak deadlock saat writer menunggu, serta urutan drop LIFO `_guard` sebelum `logger` + cek `strong_count() == 1`.
- [x] Sesuaikan unit test `config::tests::repository_configs_are_valid` agar tidak mengunci toggle `ETHUSDT` (`config/assets.yaml` dibiarkan `ETHUSDT: enabled: false` sesuai keputusan operator).
- [x] **Verifikasi P8 final (2026-12-26):**
  - Rust: `cargo fmt --all -- --check` LULUS, `cargo clippy --all-targets -- -D warnings` LULUS, `cargo test --all-targets` **`27 passed; 0 failed`** (`13 unit + 4 auth_and_guard + 6 chaos_execution + 1 control_api + 2 exchange_filters + 1 golden_parity`).
  - Python UI (`python:3.12-slim`): `ruff check --config research/pyproject.toml ui` (`All checks passed!`), `ruff format --config research/pyproject.toml --check ui` (`2 files already formatted`), `PYTHONPATH=/work pytest -v ui/tests` **`3 passed`** (fail-closed `503`, `401`/redirect `303`, login/logout + cookie `HttpOnly`).
  - Image release `scalper-bot-scalper-live` rebuilt (`DOCKER_BUILD_OK`):
    - Uji fail-closed `CONTROL_API_TOKEN` kosong pada image final: `control server failed: CONTROL_API_TOKEN must be set (fail-closed) when running --serve` (`FAIL_CLOSED_EXIT=1`).
    - Probe HTTP login flow nyata (port sementara `18008`): `/healthz -> 200`, `/` tanpa login `-> 303 /login`, `/api/replay` tanpa login `-> 401`, `/login` salah `-> 401`, `/login` benar `-> 303 /`, `/` & `/api/replay` dengan cookie `-> 200`, `/logout -> 303 /login`, `/api/replay` setelah logout `-> 401`.
  - Isolasi image (`AGENTS.md` #6): `/app` hanya berisi `bin/ config/ data/ models/ ui/` (tanpa `research/`), `BANNED_PRESENT= []`.
- [ ] *Catatan operasional:* `scalper-recorder` dijalankan di VPS (tidak dijalankan lokal). Sebelum me-restart container `scalper-live` dengan image baru, pastikan `DASHBOARD_USERNAME` dan `DASHBOARD_PASSWORD` sudah diisi di `config/.env`.
- [x] *Fix insiden 2026-12-26 (lihat [changes.md](file:///c:/Users/FUJITSU/Documents/VPS_klopi/opt/scalper-bot/changes.md)):* Perbaiki fallback env kosong (`""`) → `config/.env` di `engine/src/main.rs` dan hapus default kosong `${VAR:-}` di `docker-compose.yml`, tambah test regresi Rust (`28 passed`) & UI (`4 passed`), rebuild `scalper-live` → status **`healthy`**, `CONTROL PLANE READY` (mode `paper`), dan `GET /api/status` terautentikasi **`200 OK`**.

**Kriteria selesai P8:**
- `docker compose up` dari clone bersih berjalan dalam mode `paper`.
- Setiap endpoint memiliki automated test, termasuk penolakan akses tanpa Bearer Token.

---

### P9 — Shadow Run (2–4 Minggu)
- [x] Bangun tooling laporan harian (`research/src/scalper_research/shadow_report/daily_report.py` + `tests/test_shadow_report.py`): PnL paper bersih (Gross, Fees, Funding, Net), trade count, win rate, profit factor, MDD, fill ratio, missed fills, adverse selection (bps), latensi internal `p50`/`p95`/`p99`, RTT bursa, uptime, daftar insiden (SQLite WAL + `gaps_*.jsonl` + `summary_*.json`), **feature drift monitor** (`|z-shift|` + PSI), dan tabel perbandingan paper vs ekspektasi backtest (`data/reports/p5_holdout_report.json`).
- [x] Buat panduan deploy VPS AWS Tokyo `t3.micro` (Ubuntu 24.04 LTS, RAM 1 GB, swap 2 GB, `chrony`, Docker Engine + Compose v2, `--env-file config/.env`, SSH tunnel `8080`/`8008`, alur tarik Parquet & hot reload `.onnx` via `POST /reload`) di `docs/DEPLOY.md` (menggantikan `docs/DEPLOY_AWS_TOKYO.md`).
- [x] Buat checklist pra-live & prosedur darurat (`POST /kill`, Telegram `/kill`, fallback manual exchange) di `docs/PRELIVE_CHECKLIST.md`.
- [x] **Tetap di mode `paper`/testnet.** Tidak mengaktifkan mode live dan tidak mengubah `config/.env`.
- [x] **Verifikasi P9 (`scalper-ml:latest`):**
  - `ruff check src/scalper_research/shadow_report tests/test_shadow_report.py`: `All checks passed!`.
  - `ruff format --check src/scalper_research/shadow_report tests/test_shadow_report.py`: `3 files already formatted`.
  - `PYTHONPATH=/work/research/src pytest -v tests/test_shadow_report.py`: **`3 passed in 0.79s`**.
  - Smoke test `daily_report` pada `data/` nyata (`2026-12-25`): `DAILY REPORT OK`, output `data/reports/shadow/daily_report_2026-12-25.{md,json}` (membaca `state.db`, `summary_2026-12-25.json`, `gaps_2026-12-25.jsonl`, dan `p5_holdout_report.json` dengan angka jujur & status `NO-GO`).
- [ ] **Operasional berkelanjutan:** Jalankan shadow run minimal **2–4 minggu** tanpa insiden kritis & lakukan siklus riset ulang dengan data L2/OI asli untuk mendapatkan status **`GO`** pada holdout baru sebelum keputusan live oleh user.

**Kriteria selesai P9:**
- Minimal 2 minggu berjalan tanpa insiden kritis.
- Hasil paper konsisten dengan ekspektasi backtest.
- Keputusan masuk ke live sepenuhnya berada di tangan user.
