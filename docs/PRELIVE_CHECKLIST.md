# PRELIVE_CHECKLIST.md — Checklist Pra-Live & Prosedur Darurat

> **Status Saat Ini: `NO-GO` (berdasarkan [GO_NOGO.md](file:///c:/Users/FUJITSU/Documents/VPS_klopi/opt/scalper-bot/docs/GO_NOGO.md))**
> **DILARANG** mengaktifkan modal riil sebelum **seluruh** poin di bawah lulus dan disetujui langsung oleh user. Mode default tetap **`paper`**.

---

## 1. Gerbang Strategi & Validasi Data
- [ ] Siklus riset ulang selesai memakai **data L2 & OI asli** (`is_l2_proxy=0.0`, `is_oi_proxy=0.0`).
- [ ] Holdout baru (bukan `2026-11-13..2026-11-30`) lulus seluruh kriteria **`GO`** (`D-017`):
  - Expectancy bersih `> $0`
  - Profit Factor `>= 1.2`
  - Max Drawdown `<= 10.0%`
  - Jumlah trade OOS `>= 300`
  - Stress test `2x` slippage & latensi tetap positif
- [ ] **Shadow run 2–4 minggu** berjalan tanpa insiden kritis, dan laporan harian P9 (`data/reports/shadow/daily_report_*.md`) konsisten dengan ekspektasi backtest.
- [ ] Feature drift monitor tidak menunjukkan `DRIFT` persisten tanpa penjelasan.

## 2. Keamanan API Key & Jaringan
- [ ] **Izin Withdrawal MATI** pada API key bursa (hanya *Read* & *Futures Trading*).
- [ ] **IP Whitelist aktif** khusus ke IP statis VPS produksi.
- [ ] API key/secret, `CONTROL_API_TOKEN`, dan `DASHBOARD_USERNAME`/`DASHBOARD_PASSWORD` hanya ada di `config/.env` (`chmod 600`), **tidak pernah terlacak di git**.
- [ ] `CONTROL_API_TOKEN` acak >= 32 karakter; akses Control Plane (`8080`) dan Dashboard (`8008`) **hanya** melalui `127.0.0.1` / SSH tunnel (port tertutup di Security Group).
- [ ] Telegram control hanya menerima `chat_id` di whitelist `TELEGRAM_ALLOWED_CHAT_IDS`.

## 3. Batas Risiko & Modal Kecil
- [ ] Mulai dengan **modal uji kecil** yang siap kehilangan tanpa mengganggu kebutuhan operasional.
- [ ] Parameter `config/risk.yaml` konservatif aktif dan teruji:
  - Risiko per trade kecil (default `0.25%` ekuitas)
  - Daily max drawdown aktif (default `2.0%`)
  - Cooldown loss beruntun aktif (default `3` loss → `30` menit)
  - Slippage cap & batas notional per aset sesuai (`ETHUSDT`/`SOLUSDT` tetap `false` sampai tervalidasi)
  - *Fractional Kelly* tetap **nonaktif**
- [ ] Mode posisi (`position_mode: one_way`) dan margin (`margin_mode: cross`) diverifikasi cocok dengan akun bursa.

## 4. Kesiapan Operasional & Monitoring
- [ ] Jam sistem VPS tersinkronisasi via `chrony` (offset `< 100 ms`).
- [ ] Swap 2 GB aktif pada `t3.micro`; ruang disk bebas `> 20%`.
- [ ] Healthcheck `scalper-live` berstatus `(healthy)` dan backup berkala `data/state.db` (SQLite WAL) disiapkan.
- [ ] Uji **Binance Demo/Testnet** nyata lulus seluruh skenario (connect, order, Algo stop `reduceOnly=true`, disconnect/reconnect, emergency close).

---

## 5. Prosedur Darurat (Urutan Eskalasi)

### Langkah 1 — Kill-Switch via Control Plane API (SSH tunnel aktif)
```bash
curl -X POST http://127.0.0.1:8080/kill \
  -H "Authorization: Bearer $CONTROL_API_TOKEN"
```
Membatalkan seluruh order terbuka, menutup seluruh posisi (`reduceOnly=true`), dan mengunci engine (`killed=true`).

### Langkah 2 — Kill-Switch via Telegram
Dari akun dengan `chat_id` yang terdaftar di `TELEGRAM_ALLOWED_CHAT_IDS`, kirim perintah:
```text
/kill
```

### Langkah 3 — Fallback Manual di Exchange (Bila Bot / VPS Tidak Merespons)
1. Login langsung ke **Binance Futures Web / Mobile App** (dengan 2FA).
2. Buka tab **Open Orders** → klik **Cancel All** (termasuk tab **Conditional / Algo Orders**).
3. Buka tab **Positions** → tutup setiap posisi terbuka menggunakan **Market Close (`Reduce-Only`)**.
4. Pastikan saldo/margin kembali tanpa posisi terbuka maupun order menggantung.
5. Jika dicurigai kebocoran atau malfungsi kritis: **nonaktifkan / hapus API key** di manajemen API Binance, lalu matikan container di VPS:
   ```bash
   docker compose --env-file config/.env stop scalper-live
   ```
6. Catat kronologi insiden di laporan harian sebelum menyalakan ulang engine dalam mode `paper`.
