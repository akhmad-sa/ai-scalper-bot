# AGENTS.md — AI Crypto Fast Scalper

## Sumber kebenaran
- Spesifikasi: `docs/DRP.md`. Penyimpangan hanya boleh bila dicatat di `docs/DECISIONS.md` dan disetujui user.
- Status kerja: `docs/PROGRESS.md`. Baca di awal setiap sesi, perbarui di akhir setiap task.
- Komunikasi dalam Bahasa Indonesia. Kode, komentar, dan nama variabel dalam bahasa Inggris.

## Keputusan MVP
- Bursa: Binance USDⓈ-M Futures. Bybit/OKX/MT5 hanya disiapkan sebagai trait adapter.
- Hot Path: Rust + tokio + ort. Cold Path: Python 3.11+, Polars, Numba.
- Aset awal: BTCUSDT. ETHUSDT menyusul. SOLUSDT nonaktif.
- State live: SQLite WAL. Riset: QuestDB di kontainer terpisah.
- Parquet lokal + Polars untuk baseline cepat, dan QuestDB opsional di kontainer terpisah saat data rekaman membesar.

## Larangan keras
1. Mode default `paper`. Gunakan hanya testnet/demo. Jangan pernah mengirim order ke akun riil.
2. Jangan meminta, mencetak, me-log, atau meng-commit API key. Kredensial hanya di `config/.env`.
3. Jangan menonaktifkan risk check, kill-switch, atau test agar build lolos.
4. Jangan mengarang endpoint atau field API. Verifikasi di developers.binance.com, catat URL dan tanggal di `docs/EXCHANGE_NOTES.md`.
5. Jangan mengarang atau membagus-baguskan hasil backtest/benchmark. Laporkan angka apa adanya.
6. Jangan menjalankan download data, backtest, atau training di kontainer live.

## Catatan API (verifikasi ulang sebelum coding)
- Order kondisional (STOP_MARKET, TAKE_PROFIT_MARKET, trailing) memakai Algo Service sejak 2025-12-09, bukan endpoint order biasa.
- WebSocket stream memakai base path `/public`, `/market`, `/private`. URL lama dimatikan 2026-04-23.

## Standar kualitas
- Hot path: tanpa blocking I/O, tanpa `unwrap()`/`panic!`, log asinkron, alokasi heap diminimalkan.
- Harga dan kuantitas order dibulatkan sesuai tickSize/stepSize/minNotional dari exchangeInfo.
- Fitur di Python dan Rust harus identik (diuji dengan golden test, toleransi 1e-5).
- Tanpa look-ahead bias: semua fitur hanya memakai data sampai waktu keputusan.
- Wajib lolos: `cargo fmt`, `cargo clippy -- -D warnings`, `cargo test`, `ruff`, `pytest`.
- Commit sesuai folder yang disentuh.

## Protokol kerja
1. Kerjakan HANYA fase yang diminta.
2. Buat implementation plan dan task list, lalu tunggu persetujuan sebelum menulis kode.
3. Buktikan setiap kriteria selesai dengan output perintah yang benar-benar dijalankan.
4. Akhiri dengan laporan: selesai, belum, risiko, keputusan yang dibutuhkan.
