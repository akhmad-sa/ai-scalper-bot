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
Kerjakan research/data_pipeline.
- Rekam L2 depth, aggTrade, mark price/funding, dan open interest BTCUSDT ke QuestDB + arsip Parquet.
- Jaga integritas order book: snapshot + diff dengan pengecekan sequence; resync otomatis bila ada gap.
- Simpan exchange timestamp dan local receive timestamp.
- Auto-reconnect, laporan gap harian, pemantauan disk, docker-compose terpisah dari engine.
- Unduh data historis publik (klines, aggTrades, funding) untuk baseline.
Selesai bila: rekaman 24 jam berjalan, laporan gap tersedia, dan order book hasil rekonstruksi cocok dengan snapshot.
```
**Gate:** recorder dibiarkan terus berjalan di VPS. Fitur OBI dan absorption butuh data L2 rekaman sendiri; 

## P3 — Feature library dan backtester
```text
Kerjakan research/backtest.
- Implementasikan seluruh feature set DRP 4.1 (Trend dan Reversal) secara inkremental.
- Backtester event-driven dengan maker/taker fee, funding 8 jam (cek interval per simbol), queue position, dynamic slippage, dan latensi order yang bisa diatur.
- Walk-forward rolling pada n window: bull trending, crash likuidasi, sideways, high-volatility news. Beri purge/embargo antara IS dan OOS.
- Sisihkan holdout final yang tidak boleh disentuh sampai P5.
- Metrik lengkap DRP 4.2 ditambah jumlah trade dan PnL bersih.
- Buat baseline rule-based tanpa AI.
Selesai bila: test anti look-ahead lulus, perhitungan fee/funding cocok dengan contoh manual, dan hasil dapat direproduksi.
```
**Gate:** laporan baseline sudah Anda baca, termasuk porsi fee terhadap gross PnL.

## P4 — Training model dan ekspor ONNX
```text
Kerjakan research/training dan research/export.
- Latih LightGBM untuk Trend, Reversal, dan Regime Detector. TCN hanya bila LightGBM sudah lolos dan ada alasan terukur.
- Label harus memperhitungkan fee dan slippage (triple-barrier).
- Kalibrasi probabilitas; pilih threshold P dari data validasi, bukan OOS. Angka 0.70 hanya titik awal.
- Ekspor ONNX beserta metadata (urutan fitur, scaler, versi, rentang data).
Selesai bila: output ONNX sama dengan model asli (toleransi 1e-5) dan laporan OOS per window tersedia.
```

## P5 — Gerbang GO / NO-GO
```text
Jalankan evaluasi final pada holdout, satu kali. Jangan tuning setelahnya.
Kriteria GO (usulan): expectancy bersih > 0, profit factor >= 1.2, max drawdown <= 10%, minimal 300 trade OOS, dan hasil tetap positif pada slippage serta latensi 2x.
Tulis docs/GO_NOGO.md dengan angka asli per window. Bila gagal, nyatakan NO-GO, jelaskan penyebabnya, dan usulkan eksperimen berikutnya. Jangan melonggarkan kriteria.
```
**Gate:** NO-GO berarti kembali ke P3/P4 dengan data baru untuk holdout. P6–P7 boleh dibangun untuk uji teknis, tetapi tidak boleh ke modal riil.

## P6 — Engine inti (paper)
```text
Kerjakan engine/: connectors, ring_buffer, features, inference, oms (papertrade), risk.
- Target internal: parsing < 1 ms, fitur < 2 ms, inferensi < 3 ms, risk + serialisasi < 1 ms, total < 7 ms pada p99.
- Golden test paritas fitur Rust vs Python.
- Papertrade memakai data live dengan queue position dan slippage.
- Jika order book tidak sinkron, data basi, atau koneksi putus: blokir entry baru.
- Benchmark per tahap dengan criterion dan histogram latensi di runtime.
Selesai bila: replay data rekaman menghasilkan sinyal yang sama dengan Python, dan p50/p95/p99 dilaporkan dari pengukuran nyata.
```

## P7 — Eksekusi testnet, risk, dan kill-switch
```text
Tambahkan eksekusi ke testnet Binance.
- WebSocket Order API untuk entry, cancel, close; Algo Order untuk stop di sisi exchange (reduceOnly).
- Post-Only untuk Reversal (auto-chase terbatas), IOC/Market untuk Trend dan emergency close.
- State machine order, clientOrderId idempoten, penanganan partial fill, reject, timeout, status tidak pasti.
- Rekonsiliasi posisi saat start dan setiap reconnect; posisi tanpa stop harus segera diberi stop atau ditutup.
- Kill-switch, daily drawdown, cooldown, sizing ATR (fractional Kelly nonaktif dulu).
Selesai bila: chaos test lulus untuk putus koneksi, stop gagal dipasang, crash saat ada posisi, partial fill, dan POST /kill menutup semua posisi testnet.
```
**Gate:** seluruh chaos test lulus.

## P8 — Control Plane, dashboard, dan Docker
```text
- API /start /stop /kill /reload /status /metrics /debug dengan Bearer Token, bind ke localhost.
- Telegram control dengan whitelist chat ID.
- Hot reload atomik; config atau model tidak valid ditolak dan yang lama tetap aktif.
- Dashboard: status, PnL, latensi, fill ratio, dan trade replay (candle, entry/exit, indikator, confidence).
- Multi-stage Dockerfile + supervisord, healthcheck, volume data/, panduan deploy AWS Tokyo.
Selesai bila: docker compose up dari clone bersih berjalan dalam mode paper dan tiap endpoint punya test, termasuk penolakan tanpa token.
```

## P9 — Shadow run 2–4 minggu
```text
Buat tooling laporan harian: PnL paper bersih, fill ratio, missed fill, adverse selection, p50/p95/p99, RTT ke bursa, uptime, insiden, dan drift fitur.
Buat laporan akhir yang membandingkan paper dengan ekspektasi backtest, plus checklist pra-live: izin withdrawal mati, IP whitelist, batas modal kecil, prosedur darurat.
Jangan aktifkan mode live. Keputusan live ada pada user.
```
**Gate:** minimal 2 minggu tanpa insiden kritis dan hasil paper konsisten dengan backtest.

---

## Prompt pemulihan
**R1 — Sesi baru**
```text
Baca AGENTS.md, docs/PROGRESS.md, docs/DECISIONS.md. Ringkas posisi terakhir dan verifikasi dengan menjalankan test. Lanjutkan hanya task yang belum selesai pada fase aktif.
```
**R2 — Error berulang**
```text
Berhenti mencoba-coba. Reproduksi error dengan test minimal, tulis 3 hipotesis akar masalah, uji satu per satu, lalu perbaiki. Jangan menghapus atau melonggarkan test.
```
**R3 — Audit akhir fase**
```text
Bertindak sebagai reviewer independen. Periksa diff fase ini terhadap DRP dan AGENTS.md: look-ahead bias, race condition, secret bocor, panic di hot path, klaim tanpa bukti. Laporkan temuan menurut tingkat keparahan sebelum memperbaiki.
```
