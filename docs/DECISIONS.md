# DECISIONS.md — Keputusan Arsitektur & MVP

Terakhir diperbarui: `2026-12-25`
Status dokumen: **Baseline MVP + Keputusan User P0** (penyimpangan hanya boleh bila dicatat di sini dan disetujui user)

---

## Keputusan MVP Aktif

| ID | Tanggal | Area | Keputusan | Alasan / Catatan | Dampak terhadap DRP | Status |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **D-001** | 2026-12-24 | Bursa | **Binance USDⓈ-M Futures** sebagai bursa MVP. Bybit, OKX, dan MT5 hanya disiapkan sebagai *trait adapter*. | Fokus penyelesaian end-to-end pada satu bursa paling likuid sebelum ekspansi multi-bursa/multi-market. | Mempersempit DRP bag. 2.1 (yang menyebut Binance/Bybit/OKX secara setara). | Disetujui (`AGENTS.md`) |
| **D-002** | 2026-12-24 | Hot Path | **Rust + `tokio` + `ort` (ONNX Runtime)**. Opsi Go tidak dipakai. | Bebas GC pause, latensi deterministik `< 7 ms`, keamanan memori & tipe ketat untuk OMS/risk. | Mengunci opsi "Rust (atau Go)" di DRP 2.1, 2.2, 5, 7, 8. | Disetujui (`AGENTS.md`) |
| **D-003** | 2026-12-24 | Cold Path | **Python 3.11+, Polars, Numba**. | Ekosistem riset/ML matang; Polars & Numba cepat untuk pemrosesan data tick/event-driven backtest. | Selaras dengan DRP 2.1. *(Catatan: perlu pin 3.11/3.12, bukan 3.15 — lihat GAPS G-16.)* | Disetujui (`AGENTS.md`) |
| **D-004** | 2026-12-25 | Aset Awal | **`BTCUSDT` aktif dan `ETHUSDT` aktif** untuk uji multi-asset bersama; **`SOLUSDT` nonaktif**. Setiap aset wajib dapat diaktifkan/dinonaktifkan via `config/assets.yaml`. | User menyetujui deviasi dari `AGENTS.md` ("ETHUSDT menyusul") agar multi-asset dapat diuji sejak awal tanpa mengubah kode. | Selaras dengan DRP 3.2 (multi-asset); **deviasi resmi dari `AGENTS.md` yang disetujui user**. | Disetujui (User, P0) |
| **D-005** | 2026-12-24 | Database Live | **SQLite WAL** untuk state lokal & trade journal di kontainer live. | Ringan, zero-ops, aman untuk 1 kontainer live tanpa mengganggu CPU/RAM hot path. | Selaras dengan DRP 2.1 & 7.1. | Disetujui (`AGENTS.md`) |
| **D-006** | 2026-12-24 | Database Riset | **QuestDB** di kontainer terpisah untuk riset/data pipeline. ClickHouse tidak dipakai di MVP. | Ringan dibanding ClickHouse untuk skala 1 VPS/riset awal, ingestion cepat untuk time-series tick. | Mengunci opsi "ClickHouse / QuestDB" di DRP 2.1, 2.2, 7.2. | Disetujui (`AGENTS.md`) |
| **D-007** | 2026-12-24 | Mode Eksekusi Default | Mode default **`paper`**. Uji eksekusi hanya ke **testnet/demo**. Dilarang mengirim order ke akun riil. | Mencegah kerugian akibat bug, config salah, atau strategi yang belum tervalidasi. | Memperketat DRP 1 & 6.2 menjadi larangan keras. | Disetujui (`AGENTS.md`) |
| **D-008** | 2026-12-24 | Keamanan Kredensial | API key/secret/token hanya di `config/.env` (gitignored). Tidak boleh diminta, dicetak, di-log, atau di-commit. | Pencegahan kebocoran kredensial. | Selaras dengan DRP 3.1. | Disetujui (`AGENTS.md`) |
| **D-009** | 2026-12-24 | Integritas Test & Risk | Dilarang menonaktifkan risk check, kill-switch, atau test agar build lolos. | Menjaga keselamatan sistem & kualitas kode. | Memperkuat DRP 6.2. | Disetujui (`AGENTS.md`) |
| **D-010** | 2026-12-24 | Isolasi Kontainer | Download data, backtest, dan training **dilarang** dijalankan di kontainer live. | Mencegah contention CPU/RAM terhadap hot path. | Selaras dengan DRP 7.1. | Disetujui (`AGENTS.md`) |
| **D-011** | 2026-12-24 | Paritas Fitur | Fitur Python dan Rust harus identik, diuji dengan **golden test (toleransi `1e-6`)**; bebas look-ahead bias. | Menghindari *training-serving skew* dan hasil backtest fiktif. | Menambah kriteria terukur pada DRP 4 & 5. | Disetujui (`AGENTS.md`) |
| **D-012** | 2026-12-24 | API Bursa — Algo Order | Order kondisional (`STOP_MARKET`, `TAKE_PROFIT_MARKET`, `STOP`, `TAKE_PROFIT`, `TRAILING_STOP_MARKET`) wajib memakai **Algo Service** (berlaku sejak 2025-12-09), bukan endpoint order biasa. | Endpoint order biasa menolak tipe order kondisional (`-4120`). | Mengoreksi DRP (belum menyebut Algo Service). | Disetujui (`AGENTS.md`, diverifikasi di `EXCHANGE_NOTES.md`) |
| **D-013** | 2026-12-24 | API Bursa — WS Routing | WebSocket stream wajib memakai base path **`/public`**, **`/market`**, atau **`/private`**. URL lama dimatikan 2026-04-23. | Koneksi unrouted / path salah menyebabkan stream `/market` dan `/private` gagal diam-diam. | Mengoreksi DRP (belum menyebut pemisahan path WS). | Disetujui (`AGENTS.md`, diverifikasi di `EXCHANGE_NOTES.md`) |
| **D-014** | 2026-12-24 | Gerbang Kualitas | Wajib lolos: `cargo fmt`, `cargo clippy -- -D warnings`, `cargo test`, `ruff`, `pytest`. Commit kecil per task. | Konsistensi kualitas kode Rust dan Python. | Standar operasional baru. | Disetujui (`AGENTS.md`) |

---

| **D-015** | 2026-12-25 | Mode Posisi & Margin Futures | Default: **`One-Way` (`positionSide=BOTH`)** dan **`Cross` margin**. Keduanya **wajib dapat diubah lewat file konfigurasi**. | Pada Binance Futures, `positionSide=BOTH` mengizinkan membuka posisi long maupun short (bergantian, bukan hedging bersamaan di simbol yang sama). Bila user ingin long & short bersamaan, config harus diubah ke `Hedge Mode` (`LONG`/`SHORT`). | Mengunci celah DRP (G-21). | Disetujui (User, P0) |
| **D-016** | 2026-12-25 | Parameter Risiko Awal (`config/risk.yaml`) | Risiko per trade **`0.25%`** ekuitas, daily max drawdown **`2%`**, cooldown **`30 menit`** setelah **`3`** loss beruntun, slippage cap **`5 bps`**, *Fractional Kelly* **nonaktif** di MVP. | Dikunci sebelum melihat hasil backtest untuk mencegah overfitting/bias seleksi. | Mengunci celah DRP 6.2 (G-22). | Disetujui (User, P0) |
| **D-017** | 2026-12-25 | Kriteria GO / NO-GO (P5) | Expectancy bersih **`> 0`**, profit factor **`>= 1.2`**, max drawdown **`<= 10%`**, minimal **`300`** trade OOS, dan tetap positif pada **slippage `2x` & latensi `2x`**. | Gerbang objektif sebelum engine diprioritaskan ke validasi lanjutan/shadow run. Tidak boleh dilonggarkan setelah melihat holdout. | Menambah gerbang pada DRP 8 (G-18). | Disetujui (User, P0) |
| **D-018** | 2026-12-25 | Asumsi Fee Backtest | Konservatif **VIP 0 USDⓈ-M tanpa diskon BNB**: Maker **`0.02%` (2 bps)**, Taker **`0.05%` (5 bps)**. Dapat dikonfigurasi di file config. | Menghindari hasil backtest optimis semu. | Mengunci celah DRP 4.2 (G-12). | Disetujui (User, P0) |
| **D-019** | 2026-12-25 | Basis Bar / Timeframe Fitur | Default **`1m`**, wajib **dapat dikonfigurasi** di file konfigurasi (`config/strategies.yaml` / config fitur). | Memungkinkan pengujian beberapa horizon/timeframe tanpa mengubah kode. | Mengunci sebagian G-14. | Disetujui (User, P0) |
| **D-020** | 2026-12-25 | Standar Dokumentasi File Konfigurasi | **Setiap parameter pada seluruh file konfigurasi** (`assets.yaml`, `strategies.yaml`, `risk.yaml`, `logging.yaml`, `.env.example`) **wajib memiliki komentar eksplisit** (arti, satuan, nilai default, opsi valid, dan dampaknya). | Memudahkan audit manusia, mencegah salah setting saat perubahan mode/risiko. | Standar kualitas tambahan untuk P1 dst. | Disetujui (User, P0) |

---

## Keputusan yang Masih Menunggu Konfirmasi User (Calon D-021+)

> Bisa dikonfirmasi sekarang atau tepat sebelum fase terkait dimulai (lihat detail di [GAPS.md](file:///c:/Users/FUJITSU/Documents/VPS_klopi/opt/scalper-bot/docs/GAPS.md)):

| **D-021** | 2026-12-25 | Standar Stop-Loss Algo Order (P7) | Menggunakan **`quantity` + `reduceOnly=true`** pada `STOP_MARKET` via Algo Order Service (`algoOrder.place` / `POST /fapi/v1/algoOrder`). | Sesuai arahan user P7; mendukung partial fill sizing secara presisi (mutually exclusive dengan `closePosition=true`). | Mengunci `Calon D-021` & G-07. | Disetujui (User, P7) |
| **D-022** | 2026-12-25 | Jenis Kunci API WebSocket (P7) | Mendukung **`Ed25519` (`session.logon`)** maupun **`HMAC-SHA256`** (signing per frame) berdasarkan isi `config/.env`. | Fleksibel tanpa mengubah kode; `Ed25519` disarankan untuk mengurangi overhead signing di hot path. | Mengunci `Calon D-022` & G-10. | Disetujui (User, P7) |
- **Calon D-023 — Fitur Open Interest (P2/P3):** Tetap direkam & dipakai via polling REST 10–30 detik atau ditunda *(dipakai aktif di P2 recorder via REST polling `15s`)*.
- **D-024 — Usulan Teknis Lain di `GAPS.md` (Disetujui User, 2026-12-25):** Roadmap P0–P9 resmi dipakai (`docs/PROGRESS.md`), internal IPC memakai channel in-process tanpa ZeroMQ/SHM, stack dashboard MVP menggunakan FastAPI + Lightweight Charts (dengan opsi endpoint `/metrics` Prometheus), dan `Extreme Volatility` **selalu** memblokir entry baru tanpa memandang `strategy_override`.
