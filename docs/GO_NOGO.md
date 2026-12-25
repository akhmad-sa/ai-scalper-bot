# GO_NOGO.md — Keputusan Gerbang Final P5 (Evaluasi Holdout Satu Kali)

> **KEPUTUSAN FINAL: `NO-GO`**
> Evaluasi dijalankan **tepat satu kali** pada holdout terkunci `2026-11-13 00:00 .. 2026-11-30 23:59 UTC` (`18 hari`, `25.920` bar `1m`/simbol) **tanpa** retraining, re-kalibrasi, ataupun tuning threshold setelah melihat hasil.
> **Dilarang ke modal riil.** Sesuai Gate P5, pengembangan **P6–P8** tetap boleh dilanjutkan hanya untuk **uji teknis dalam mode `paper`/testnet**. Untuk kembali ke jalur validasi strategi, wajib menggunakan **data holdout baru** yang belum pernah dilihat.

---

## 1. Artefak Model & Konfigurasi yang Dievaluasi

- Waktu evaluasi (UTC): `2026-12-25T07:23:29.326443+00:00`
- Sumber JSON lengkap: `data/reports/p5_holdout_report.json`
- Mode fitur saat latih & evaluasi: **`is_l2_proxy=1.0`**, **`is_oi_proxy=1.0`** (tanpa L2 rekaman & OI historis asli)
- Fee: Maker `2.0 bps` / Taker `5.0 bps` (VIP 0, tanpa diskon BNB)
- Ekuitas awal per pengujian: `$10,000.00` (`BTCUSDT max_notional=$1,000`, `ETHUSDT max_notional=$500`)

| Model | SHA-256 (`models/active/*.onnx`) | Temperature | Threshold `P*` |
| :--- | :--- | ---: | ---: |
| `trend.onnx` | `f2e21a0bdd1626d888913a83f78051d8affc23af1f8961e5106afeaa635231df` | `0.9645` | `0.45` |
| `reversal.onnx` | `c0e6e5473509cdb61f922b23cd4513882c10ce8e086b13ccf3c7eff20574311a` | `0.9631` | `0.45` |
| `regime.onnx` | `2107a4b040ea1d2170fa9ce4d287155f60c2121834761b45c92725b243eafe63` | `0.9616` | — (`argmax`) |

---

## 2. Checklist Kriteria GO / NO-GO (D-017 — Tidak Dilonggarkan)

| Kriteria | Ambang Wajib | Portofolio (`normal_1x`) | `BTCUSDT` (`auto`) | `ETHUSDT` (`trend`) | Status |
| :--- | :--- | ---: | ---: | ---: | :--- |
| Expectancy bersih | `> $0` | `-$0.6258` (`-11.07 bps`) | `-$1.3715` (`-13.72 bps`) | `-$0.5380` (`-10.76 bps`) | **GAGAL** |
| Profit Factor | `>= 1.2` | `0.234` | `0.226` | `0.236` | **GAGAL** |
| Max Drawdown | `<= 10.0%` | `0.24%` | `0.05%` | `0.19%` | LULUS |
| Jumlah Trade OOS | `>= 300` | `38` | `4` | `34` | **GAGAL** |
| Stress `2x` (slippage & latensi) | Net `> $0` & Exp `> $0` | Net `-$23.48` / Exp `-$0.6180` | Net `-$5.73` / Exp `-$1.4313` | Net `-$17.76` / Exp `-$0.5223` | **GAGAL** |
| **Keputusan** | Semua wajib lulus | **`NO-GO`** | **`NO-GO`** | **`NO-GO`** | **`NO-GO`** |

---

## 3. Ringkasan Agregat Holdout (Normal `1x` vs Stress `2x`)

| Entitas & Skenario | Trades | Missed | Fill% | Win% | PF | Gross $ | Fees $ | Funding $ | Net $ | Exp/Trade | Fee/GrossProfit | MDD | Avg Hold |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `BTCUSDT` `normal_1x` | `4` | `1` | `80.0%` | `25.00%` | `0.226` | `-$2.99` | `$2.50` | `$0.00` | **`-$5.49`** | `-$1.3715` (`-13.72 bps`) | `125.0%` | `0.05%` | `6.00m` |
| `BTCUSDT` `stress_2x` | `4` | `1` | `80.0%` | `25.00%` | `0.218` | `-$3.23` | `$2.50` | `$0.00` | **`-$5.73`** | `-$1.4313` (`-14.31 bps`) | `125.0%` | `0.06%` | `4.75m` |
| `ETHUSDT` `normal_1x` | `34` | `0` | `100.0%` | `17.65%` | `0.236` | `-$2.04` | `$16.25` | `$0.00` | **`-$18.29`** | `-$0.5380` (`-10.76 bps`) | `170.9%` | `0.19%` | `3.59m` |
| `ETHUSDT` `stress_2x` | `34` | `0` | `100.0%` | `20.59%` | `0.251` | `-$1.81` | `$15.95` | `$0.00` | **`-$17.76`** | `-$0.5223` (`-10.45 bps`) | `163.8%` | `0.18%` | `4.15m` |
| **PORTFOLIO `normal_1x`** | **`38`** | **`1`** | **`97.4%`** | **`18.42%`** | **`0.234`** | **`-$5.03`** | **`$18.75`** | **`$0.00`** | **`-$23.78`** | **`-$0.6258` (`-11.07 bps`)** | **`162.9%`** | **`0.24%`** | **`3.84m`** |
| **PORTFOLIO `stress_2x`** | **`38`** | **`1`** | **`97.4%`** | **`21.05%`** | **`0.243`** | **`-$5.03`** | **`$18.45`** | **`$0.00`** | **`-$23.48`** | **`-$0.6180` (`-10.85 bps`)** | **`157.2%`** | **`0.23%`** | **`4.21m`** |

---

## 4. Hasil Asli per Window Holdout (3 Window × 6 Hari)

### `BTCUSDT` (`strategy_override: auto`) — `normal_1x`

| Win | Rezim | Periode (UTC) | Trades | Missed | Win% | PF | Gross $ | Fees $ | Fund $ | Net $ | Exp (bps) | MDD |
| ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | `liquidation_crash` | `2026-11-13..2026-11-18` | `0` | `0` | `0.0%` | `n/a` | `0.00` | `0.00` | `0.00` | `0.00` | `0.00` | `0.00%` |
| 2 | `liquidation_crash` | `2026-11-19..2026-11-24` | `4` | `1` | `25.0%` | `0.226` | `-2.99` | `2.50` | `0.00` | `-5.49` | `-13.72` | `0.06%` |
| 3 | `sideways` | `2026-11-25..2026-11-30` | `0` | `0` | `0.0%` | `n/a` | `0.00` | `0.00` | `0.00` | `0.00` | `0.00` | `0.00%` |

### `BTCUSDT` (`strategy_override: auto`) — `stress_2x`

| Win | Rezim | Periode (UTC) | Trades | Missed | Win% | PF | Gross $ | Fees $ | Fund $ | Net $ | Exp (bps) | MDD |
| ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | `liquidation_crash` | `2026-11-13..2026-11-18` | `0` | `0` | `0.0%` | `n/a` | `0.00` | `0.00` | `0.00` | `0.00` | `0.00` | `0.00%` |
| 2 | `liquidation_crash` | `2026-11-19..2026-11-24` | `4` | `1` | `25.0%` | `0.218` | `-3.23` | `2.50` | `0.00` | `-5.73` | `-14.31` | `0.06%` |
| 3 | `sideways` | `2026-11-25..2026-11-30` | `0` | `0` | `0.0%` | `n/a` | `0.00` | `0.00` | `0.00` | `0.00` | `0.00` | `0.00%` |

### `ETHUSDT` (`strategy_override: trend`) — `normal_1x`

| Win | Rezim | Periode (UTC) | Trades | Missed | Win% | PF | Gross $ | Fees $ | Fund $ | Net $ | Exp (bps) | MDD |
| ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | `liquidation_crash` | `2026-11-13..2026-11-18` | `10` | `0` | `10.0%` | `0.149` | `-1.47` | `4.85` | `0.00` | `-6.32` | `-12.64` | `0.07%` |
| 2 | `liquidation_crash` | `2026-11-19..2026-11-24` | `19` | `0` | `21.1%` | `0.343` | `+0.42` | `8.90` | `0.00` | `-8.48` | `-8.93` | `0.10%` |
| 3 | `liquidation_crash` | `2026-11-25..2026-11-30` | `5` | `0` | `20.0%` | `0.037` | `-0.99` | `2.50` | `0.00` | `-3.49` | `-13.95` | `0.03%` |

### `ETHUSDT` (`strategy_override: trend`) — `stress_2x`

| Win | Rezim | Periode (UTC) | Trades | Missed | Win% | PF | Gross $ | Fees $ | Fund $ | Net $ | Exp (bps) | MDD |
| ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | `liquidation_crash` | `2026-11-13..2026-11-18` | `10` | `0` | `20.0%` | `0.081` | `-3.11` | `4.70` | `0.00` | `-7.80` | `-15.61` | `0.08%` |
| 2 | `liquidation_crash` | `2026-11-19..2026-11-24` | `19` | `0` | `26.3%` | `0.465` | `+2.72` | `8.75` | `0.00` | `-6.03` | `-6.35` | `0.08%` |
| 3 | `liquidation_crash` | `2026-11-25..2026-11-30` | `5` | `0` | `0.0%` | `0.000` | `-1.42` | `2.50` | `0.00` | `-3.92` | `-15.67` | `0.04%` |

---

## 5. Analisis Penyebab `NO-GO`

1. **Fee drag mendominasi edge kotor:** Total fee (`$18.75`) mencapai **`162.9%` dari gross profit (`$11.51`)** dan gross PnL sendiri negatif (`-$5.03`). Pada bar `1m`, biaya taker round-trip `10 bps` terlalu tinggi untuk rata-rata waktu tahan hanya **`3.84` menit**.
2. **Mismatch antara horizon labeling vs exit eksekusi:** Model dilatih dengan target *triple-barrier* `30` bar (`TP >= 30 bps`, `SL >= 18 bps`), tetapi trailing stop ketat pada backtester memotong hampir semua posisi di `3.6–6.0` menit sebelum pergerakan cukup besar untuk menutup biaya fee.
3. **Absennya sinyal mikrostruktur L2 & OI asli:** Model P4 dilatih di mode proxy (`is_l2_proxy=1.0`, `is_oi_proxy=1.0`), sehingga fitur paling krusial DRP 4.1 (OBI asli 20 level, wall absorption, dan perubahan OI) tidak tersedia.
4. **Regime Detector terlalu agresif memblokir entry / distribusi rezim bergeser:** 5 dari 6 sub-window holdout berlabel `liquidation_crash`; kombinasi `extreme_volatility_blocks_entry: true` + `threshold=0.45` menekan sampel trade menjadi hanya `38` (`< 300`).
5. **MDD `<= 10%` lolos hanya secara artifisial** karena jumlah trade sangat kecil (`38`).

---

## 6. Rencana Eksperimen Berikutnya (Untuk Siklus Riset Baru — Wajib Holdout Baru!)

> **Aturan:** Holdout `2026-11-13 .. 2026-11-30` **sudah terpakai** (jangan dipakai lagi untuk tuning/validasi). Unduh/kumpulkan periode baru sebagai holdout berikutnya.

1. **Data mikrostruktur asli (P2 Recorder):** Kumpulkan minimal 2–4 minggu rekaman **L2 diff depth + aggTrade + markPrice + OI** dari VPS agar `is_l2_proxy=0.0` dan `is_oi_proxy=0.0` tersedia penuh.
2. **Samakan aturan exit backtester dengan barrier labeling:** Uji trailing stop yang lebih longgar / exit berbasis barrier TP-SL penuh (`30` bar) agar tidak keluar dini di menit ke-3–4.
3. **Uji timeframe & biaya maker-first:** Bandingkan `bar_timeframe: 5m` dan `15m` (di mana rasio `ATR / 10 bps fee` jauh lebih sehat) serta strategi **Post-Only (`maker` entry & exit)** untuk menekan round-trip fee dari `10 bps` → `4 bps`.
4. **Perpanjang periode historis (6–12 bulan):** Perluas *research pool* agar setiap rezim (`bull_trending`, `liquidation_crash`, `sideways`, `high_volatility_news`) punya cukup sampel dan kalibrasi probabilitas tidak terjebak di batas `0.45`.
5. **Lanjutkan uji teknis P6–P8 (mode `paper`/testnet saja):** Pembangunan engine Rust, golden test parity, benchmark `< 7 ms`, Control Plane, dan Docker tetap berjalan paralel sambil recorder P2 mengumpulkan data L2 asli — **dilarang masuk modal riil** sampai siklus riset baru memperoleh **`GO`** pada holdout baru.
