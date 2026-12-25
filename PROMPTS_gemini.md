# Paket Prompt Antigravity — AI Crypto Fast Scalper

## Cara pakai
1. Buat folder `ai-crypto-fast-scalper/`, simpan `AGENTS.md` di root, dan salin DRP menjadi `docs/DRP.md`.
2. Buka di Antigravity, pilih **Planning mode**.
3. Jalankan prompt berurutan (P0 → P9). Tinjau implementation plan sebelum menyetujui.
4. Lanjut hanya bila **Gate** lulus. Bila sesi baru, awali dengan prompt R1.

Angka bertanda (usulan) tidak ada di DRP. Ubah sesuai selera risiko Anda **sebelum** melihat hasil backtest, bukan sesudahnya.

---

## P0 — Orientasi dan audit DRP (tanpa kode)
```text
Baca AGENTS.md dan docs/DRP.md secara penuh. Jangan menulis kode.
Hasilkan:
1. docs/PROGRESS.md: checklist fase P1–P9 beserta kriteria selesainya.
2. docs/DECISIONS.md: keputusan MVP dari AGENTS.md.
3. docs/GAPS.md: kontradiksi, asumsi, dan hal yang belum dispesifikasi di DRP (termasuk perubahan API Binance), masing-masing dengan usulan solusi.
4. docs/EXCHANGE_NOTES.md: hasil verifikasi dokumentasi resmi untuk market stream, WebSocket Order API, Algo Order, User Data Stream, testnet, rate limit, dan fee. Sertakan URL.
5. Daftar tool yang perlu terpasang (versi Rust, Python, Docker).
Lalu berhenti dan ajukan pertanyaan yang benar-benar menghambat.
```
**Gate:** Anda sudah menjawab pertanyaan dan menyetujui GAPS.md.

## P1 — Fondasi monorepo dan konfigurasi
```text
Kerjakan P1 sesuai DRP bagian 2.2 dan 3.
- Buat struktur monorepo, .gitignore, .env.example, README.
- Buat assets.yaml, strategies.yaml, risk.yaml, logging.yaml dengan skema tervalidasi di Rust dan Python. Config tidak valid = gagal start dengan pesan jelas.
- risk.yaml (usulan): risiko per trade 0.25% ekuitas, daily max drawdown 2%, cooldown 30 menit setelah 3 loss beruntun, slippage cap 5 bps.
- Siapkan CI lint dan test.
Selesai bila: build dan test lulus, test membuktikan config salah ditolak, dan .env tidak terlacak git.
```
**Gate:** tidak ada secret di riwayat git.

## P2 — Recorder data (jalankan sedini mungkin)
```text
Kondisi: P1 sudah selesai. Baca AGENTS.md dan docs/PROGRESS.md. Jangan ulang fondasi P1.
Kerjakan research/data_pipeline sesuai DRP bagian 2.1 dan 2.2:
- Rekam L2 depth (10–20 level), aggTrade, mark price/funding, dan open interest untuk seluruh simbol enabled: true di config/assets.yaml (default: BTCUSDT).
- Gunakan base path WebSocket Binance USDⓈ-M Futures terbaru (/public, /market, /private) sesuai catatan AGENTS.md; verifikasi dan catat URL resminya di docs/EXCHANGE_NOTES.md.
- Jaga integritas order book: snapshot + diff dengan pengecekan sequence dan auto-resync bila ada gap.
- Simpan exchange timestamp dan local receive timestamp ke arsip Parquet (serta QuestDB opsional di docker-compose terpisah dari engine).
- Tambahkan auto-reconnect, laporan gap, dan pemantauan disk.
- Unduh data historis publik (klines, aggTrades, funding) untuk kebutuhan baseline P3.
Selesai bila: recorder berjalan stabil di background dan data historis publik siap dipakai.
```

## P3 — Feature library dan backtester
```text
Kerjakan research/backtest sesuai DRP bagian 4.1 dan 4.2.
- Implementasikan feature set Trend (EMA 9/21/50, VWAP slope, ADX, ROC, Volume Spike, OBI, CVD, OI) dan Reversal (BB 2.5σ–3σ, Z-Score, divergensi RSI/CVD, exhaustion wick, absorption, Funding Rate) secara inkremental tanpa look-ahead bias.
- Sediakan fallback proxy (volume/taker delta) jika data L2 rekaman belum cukup panjang untuk backtest awal.
- Backtester event-driven (Python + Polars): maker/taker fee, funding 8 jam (cek interval per simbol), queue position, dynamic slippage, dan latensi order yang bisa diatur.
- Walk-forward rolling pada n window: bull trending, crash likuidasi, sideways, dan high-volatility news dengan purge/embargo antara IS dan OOS.
- Sisihkan holdout final (jangan disentuh sampai P5).
- Buat baseline rule-based tanpa AI dan hitung metrik lengkap DRP 4.2 + jumlah trade + PnL bersih + porsi fee vs gross PnL.
Selesai bila: ruff & pytest lulus, test anti look-ahead lulus, dan hitungan fee/funding cocok dengan contoh manual.
```

## P4 — Training model dan ekspor ONNX
```text
Kerjakan research/training dan research/export sesuai DRP bagian 2.1 dan 4.1.
- Latih LightGBM untuk Follow the Trend, Reversal, dan Market Regime Detector. (TCN hanya bila LightGBM sudah terukur dan ada alasan kuat).
- Gunakan triple-barrier labeling yang sudah memperhitungkan maker/taker fee dan slippage.
- Kalibrasi probabilitas dan pilih threshold P dari data validasi (angka 0.70 hanya titik awal).
- Ekspor ke models/active/ (*.onnx) beserta metadata JSON (urutan fitur, scaler, versi, rentang data).
Selesai bila: output ONNX sama dengan model LightGBM (toleransi 1e-5) dan laporan OOS per window tersedia.
```

## P5 — Gerbang GO / NO-GO
```text
Jalankan evaluasi final pada holdout satu kali. Jangan lakukan tuning setelah melihat hasil.
- Catat hasil asli per window di docs/GO_NOGO.md (expectancy bersih, profit factor, max drawdown, jumlah trade OOS, serta uji ketahanan slippage & latensi 2x).
- Jangan melonggarkan kriteria atau membagus-baguskan angka.
- Catatan: bila NO-GO, catat penyebab dan rencana eksperimen fitur/data baru, namun P6–P8 tetap boleh dilanjutkan untuk uji teknis dalam mode paper/testnet (bukan modal riil).

## P6 — Engine inti (paper)
```text
Kerjakan engine/ sesuai DRP bagian 2.2 dan 5: connectors, ring_buffer, features, inference (ort/ONNX), oms (papertrade), risk.
- Pastikan tidak ada blocking I/O, tanpa unwrap()/panic! di hot path, dan log bersifat asinkron.
- Terapkan pembulatan harga & kuantitas sesuai tickSize, stepSize, dan minNotional dari exchangeInfo.
- Papertrade memakai data WebSocket live dengan simulasi queue position dan slippage.
- Blokir entry baru bila order book tidak sinkron, data basi, atau koneksi putus.
- Golden test paritas fitur Rust vs Python (toleransi 1e-5 sampai 1e-6).
- Benchmark per tahap & histogram latensi runtime (target internal total < 7 ms: parsing < 1 ms, fitur < 2 ms, inferensi < 3 ms, risk + serialisasi < 1 ms). Laporkan p50/p95/p99 apa adanya.
Selesai bila: cargo fmt, cargo clippy -- -D warnings, dan cargo test lulus, serta replay data menghasilkan sinyal yang identik dengan Python.
```

## P7 — Eksekusi testnet, risk, dan kill-switch
```text
Tambahkan eksekusi ke Binance USDⓈ-M Futures Testnet/Demo sesuai DRP bagian 5 dan 6.2.
- Gunakan WebSocket Order API untuk entry, cancel, close; dan Algo Service untuk stop-loss kondisional di sisi exchange (reduceOnly=true) sesuai verifikasi docs/EXCHANGE_NOTES.md.
- Post-Only untuk Reversal (auto-chase terbatas), IOC/Market untuk Trend dan emergency close.
- State machine order, clientOrderId idempoten, penanganan partial fill, reject, timeout, dan status tidak pasti.
- Rekonsiliasi posisi saat start dan reconnect; posisi tanpa stop harus segera diberi stop atau ditutup.
- Aktifkan risk guardrails dari config/risk.yaml: daily drawdown, consecutive loss cooldown, kill-switch, dan sizing ATR (fractional Kelly nonaktif dulu).
- Jaga mode default tetap paper; kredensial hanya dibaca dari config/.env.
Selesai bila: chaos test lulus (putus koneksi, stop gagal dipasang, crash saat ada posisi, partial fill, dan emergency close menutup seluruh posisi testnet).
```
**Gate:** seluruh chaos test lulus.

## P8 — Control Plane, dashboard, dan Docker
```text
Kerjakan control/ dan ui/ sesuai DRP bagian 6.1 dan 7.1.
- API lokal (bind ke localhost, Bearer Token dari config/.env): /start, /stop, /kill, /reload, /status, /metrics, /debug.
- Telegram control dengan whitelist chat ID.
- Hot reload atomik untuk config YAML dan model .onnx; config/model tidak valid wajib ditolak dan yang lama tetap aktif.
- Dashboard ringan: status aset, PnL, latensi p50/p95/p99, fill ratio, dan Interactive Trade Replay (candle, entry/exit, indikator, confidence).
- Kemas dalam 1 Docker container: multi-stage Dockerfile + supervisord + SQLite WAL + healthcheck + volume data/.
- Pastikan proses download data, backtest, dan training tidak masuk ke dalam kontainer live.
Selesai bila: docker compose up dari clone bersih berjalan dalam mode paper dan semua endpoint lulus test (termasuk penolakan 401 tanpa token).
```

## P9 — Shadow run 2–4 minggu
```text
Buat tooling laporan harian dan panduan deploy VPS (AWS Tokyo / Singapore) sesuai DRP bagian 2.1 dan 8.
- Laporan harian: PnL paper bersih, fill ratio, missed fill, adverse selection, p50/p95/p99, RTT ke bursa, uptime, insiden, dan drift fitur.
- Buat laporan perbandingan hasil paper vs ekspektasi backtest.
- Buat checklist pra-live (izin withdrawal mati, IP whitelist, batas modal kecil, prosedur darurat).
- Jangan pernah mengaktifkan mode live real money. Keputusan live ada pada user.
```
**Gate:** minimal 2 minggu tanpa insiden kritis dan hasil paper konsisten dengan backtest.

---

## Prompt pemulihan
**R1 — Sesi baru**
```text
Baca AGENTS.md, docs/PROGRESS.md, dan docs/DECISIONS.md. Ringkas posisi terakhir, verifikasi dengan test terkait, lalu lanjutkan task yang belum selesai di fase aktif.
```
**R2 — Error berulang**
```text
Berhenti mencoba-coba. Reproduksi error dengan test minimal, tulis 3 hipotesis akar masalah, uji satu per satu, lalu perbaiki tanpa menghapus atau melonggarkan test.
```
**R3 — Audit akhir fase**
```text
Bertindak sebagai reviewer independen. Periksa diff fase ini terhadap DRP dan AGENTS.md: look-ahead bias, race condition, secret bocor, unwrap()/panic! di hot path, klaim tanpa bukti. Laporkan temuan menurut tingkat keparahan sebelum memperbaiki.
```
