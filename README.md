# AI Crypto Fast Scalper

Sistem *automated fast scalping* untuk **Binance USDⓈ-M Futures** dengan arsitektur terpisah:
- **Hot Path (`engine/`):** Rust + `tokio` + `ort` (ONNX Runtime) untuk eksekusi ultra-low latency.
- **Cold Path (`research/`):** Python 3.11+ (`Polars`, `Numba`, `LightGBM`) untuk recorder data, backtest *walk-forward*, training model, dan ekspor ONNX.
- **State Live:** SQLite WAL (`data/`).
- **Riset Time-Series:** QuestDB (kontainer terpisah dari engine live).

> **Mode default: `paper`.** Sistem ini dilarang mengirim order ke akun riil. Uji eksekusi hanya ke lingkungan **Demo/Testnet** Binance.

## Dokumentasi Proyek
- [AGENTS.md](AGENTS.md) — Aturan, standar kualitas, dan protokol kerja.
- [docs/DRP.md](docs/DRP.md) — Spesifikasi utama (Development Requirements Plan).
- [docs/PROGRESS.md](docs/PROGRESS.md) — Status dan checklist fase P0–P9.
- [docs/DECISIONS.md](docs/DECISIONS.md) — Keputusan arsitektur & MVP yang disetujui.
- [docs/GAPS.md](docs/GAPS.md) — Audit kontradiksi, celah, dan mitigasi DRP.
- [docs/EXCHANGE_NOTES.md](docs/EXCHANGE_NOTES.md) — Catatan verifikasi dokumentasi resmi Binance USDⓈ-M Futures.

## Struktur Direktori
```text
config/     # Konfigurasi YAML & .env.example (seluruh parameter berkomentar eksplisit)
engine/     # Hot Path — Rust execution engine
research/   # Cold Path — Python data pipeline, backtest, training, export ONNX
models/     # Artefak model ONNX aktif & arsip (file biner diabaikan git)
ui/         # Dashboard lokal ringan (P8)
data/       # Volume persisten SQLite WAL & log (diabaikan git)
docker/     # Dockerfile & docker-compose (P2 / P8)
docs/       # Spesifikasi & catatan proyek
```

## Setup Awal (P1)
1. Salin template environment (jangan pernah commit `config/.env`):
   ```bash
   cp config/.env.example config/.env
   ```
2. Toolchain yang dibutuhkan:
   - **Rust** stable (1.85+) dengan komponen `rustfmt` dan `clippy`.
   - **Python** `3.11` atau `3.12` (disarankan dengan `uv`).
   - **Docker** + Docker Compose v2 (untuk P2/P8).

## Verifikasi Validasi Konfigurasi
### Rust (`engine/`)
```bash
cd engine
cargo fmt --check
cargo clippy -- -D warnings
cargo test
cargo run -- --config-dir ../config
```

### Python (`research/`)
```bash
cd research
uv venv --python 3.12
uv pip install -e ".[dev]"
ruff check .
ruff format --check .
pytest
```

## Keamanan Kredensial
- Seluruh API key, secret, bearer token, dan Telegram token **hanya** boleh berada di `config/.env`.
- Jangan menaruh kredensial di file YAML, source code, log, maupun riwayat Git.
- Pada sisi bursa (saat uji Demo/Testnet), aktifkan hanya izin yang diperlukan (**tanpa Withdrawal**).
