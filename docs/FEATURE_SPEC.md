# FEATURE_SPEC.md — Spesifikasi Fitur Inkremental (Python ↔ Rust Parity)

Tanggal penguncian: `2026-12-25`
Versi skema fitur: **`v1.0`**
Tipe numerik wajib: IEEE-754 **`float64` (`f64`)**
Toleransi parity Python vs Rust (P6 golden test): **`<= 1e-5`** (`AGENTS.md`; target presisi `f64` aktual umumnya `< 1e-10`).

> **Aturan Anti Look-Ahead:**
> Setiap fitur pada bar `t` (`close_time = t_close`) **hanya** boleh menggunakan:
> 1. OHLCV & taker volume bar `0..=t`.
> 2. Snapshot L2 dengan `exchange_ts_ms <= t_close`.
> 3. Polling OI dengan `exchange_ts_ms <= t_close`.
> 4. Event `fundingRate` yang **sudah terjadi** (`exchange_ts_ms <= t_close`).
>
> Dilarang memakai `shift(-k)`, *centered rolling*, global scaler sebelum split, atau harga/volume bar `t+1`.

---

## 1. Pemisahan Dataset & Holdout Final (Dikunci Sebelum Backtest)

| Split | Rentang Tanggal (UTC) | Bar `1m` / Simbol | Status |
| :--- | :--- | ---: | :--- |
| **Research / Walk-Forward Pool (~80%)** | `2026-09-01 00:00 .. 2026-11-12 23:59` | `105,120` | Dipakai P3 & P4 |
| **Holdout Final Terkunci (~20%)** | `2026-11-13 00:00 .. 2026-11-30 23:59` | `25,920` | **DILARANG disentuh sampai P5** |

*Konfigurasi walk-forward default (P3):*
- `is_bars = 14 * 1440` (`14 hari`)
- `purge_bars = max_hold_bars` (`15` bar dari `config/strategies.yaml`)
- `embargo_bars = 60` (`60` bar / 1 jam)
- `oos_bars = 7 * 1440` (`7 hari`)
- `step_bars = 7 * 1440` (`7 hari`, sehingga OOS antar window tidak tumpang tindih)

---

## 2. Daftar Fitur Inkremental (`FEATURE_NAMES`, Urutan Terkunci)

Konstanta pengaman pembagi nol: `EPS = 1e-12`.

### A. Follow the Trend (DRP 4.1.A)

| # | Nama Fitur | Rumus Inkremental (Bar `t`) | Mode Proxy / Catatan |
| ---: | :--- | :--- | :--- |
| 1 | `ema_fast` | `α = 2/(N_fast+1)`, init `close[0]`, default `N_fast=9` | Rekursif eksak |
| 2 | `ema_mid` | `α = 2/(N_mid+1)`, init `close[0]`, default `N_mid=21` | Rekursif eksak |
| 3 | `ema_slow` | `α = 2/(N_slow+1)`, init `close[0]`, default `N_slow=50` | Rekursif eksak |
| 4 | `ema_spread_norm` | `(ema_fast - ema_slow) / max(close, EPS)` | Skala harga bebas |
| 5 | `vwap` | `cum_pv / max(cum_vol, EPS)` dengan `tp = (H+L+C)/3`, reset saat UTC day berubah | Reset harian kausal |
| 6 | `vwap_slope` | `(vwap[t] - vwap[t-5]) / max(close[t], EPS)` | `0.0` bila histori `< 6` bar |
| 7 | `adx` | Wilder smoothing (`period=14`) dari `TR`, `+DM`, `-DM`, `DX` | Rentang `[0, 100]` |
| 8 | `roc` | `(close[t] - close[t-10]) / max(close[t-10], EPS)` | Default `roc_period=10` |
| 9 | `vol_spike_ratio` | `volume[t] / max(mean(volume[t-20..t-1]), EPS)` | Memakai 20 bar **sebelumnya** (eksklusif `t`) |
| 10 | `obi` | L2 asli: `(Σ bid_qty_N - Σ ask_qty_N) / max(Σ bid_qty_N + Σ ask_qty_N, EPS)` | Proxy (`is_l2_proxy=1.0`): `(taker_buy_vol - taker_sell_vol) / max(volume, EPS)` |
| 11 | `cvd` | Kumulatif `delta = 2 * taker_buy_vol - volume` (reset UTC day berubah) | Akurat dari `klines` & `aggTrade` |
| 12 | `cvd_slope` | `(cvd[t] - cvd[t-5]) / max(mean_vol_20 * 5, EPS)` | Dinormalisasi rata-rata volume |
| 13 | `oi_pct_change` | OI asli: `(oi[t] - oi[t-5]) / max(oi[t-5], EPS)` | Proxy (`is_oi_proxy=1.0`): `0.0` (netral, bukan angka karangan) |

### B. Reversal (DRP 4.1.B)

| # | Nama Fitur | Rumus Inkremental (Bar `t`) | Mode Proxy / Catatan |
| ---: | :--- | :--- | :--- |
| 14 | `bb_upper` | `sma_20 + bb_stddev * std_20` (`ddof=0`, default `bb_stddev=2.5`) | Window rolling `20` bar |
| 15 | `bb_lower` | `sma_20 - bb_stddev * std_20` | Window rolling `20` bar |
| 16 | `bb_pct_b` | `(close - bb_lower) / max(bb_upper - bb_lower, EPS)` | `0.5` bila `std == 0` |
| 17 | `bb_dist_sigma` | `(close - sma_20) / max(std_20, EPS)` (sama dengan `price_zscore`) | Rentang tipikal `[-4, 4]` |
| 18 | `price_zscore` | `(close - sma_20) / max(std_20, EPS)` | `0.0` bila `std == 0` |
| 19 | `rsi` | Wilder RSI (`period=14`) | `50.0` bila `avg_gain == avg_loss == 0` |
| 20 | `rsi_div_signal` | Lookback `10` bar (`t-10..t-1`): `+1` bullish (`close < min_prev` & `rsi > rsi_at_min_prev`), `-1` bearish (`close > max_prev` & `rsi < rsi_at_max_prev`), else `0` | Murni kausal |
| 21 | `cvd_div_signal` | Sama seperti `rsi_div_signal`, menggunakan `cvd` alih-alih `rsi` | Murni kausal |
| 22 | `wick_upper_ratio` | `(H - max(O, C)) / max(H - L, EPS)` | `0.0` bila `H == L` |
| 23 | `wick_lower_ratio` | `(min(O, C) - L) / max(H - L, EPS)` | `0.0` bila `H == L` |
| 24 | `exhaustion_wick_score` | `(wick_lower_ratio - wick_upper_ratio) * min(vol_spike_ratio, 5.0)` | `+` = lower sweep (bullish), `-` = upper sweep (bearish) |
| 25 | `absorption_score` | L2 asli: `(abs(delta) / max(top_wall_qty, EPS)) / max(abs(C-O)/atr, 0.1)` | Proxy (`is_l2_proxy=1.0`): `(abs(delta) / max(mean_vol_20, EPS)) / max(abs(C-O)/atr, 0.1)` |
| 26 | `funding_rate` | Forward-fill kausal event `fundingRate` terakhir (`funding_ts <= bar_close_ts`) | `0.0` sebelum event pertama |
| 27 | `funding_zscore` | `(funding_rate - mean_30) / max(std_30, EPS)` dari 30 event funding terakhir | Deteksi funding ekstrem |

### C. Fitur Bantu Risiko & Flag Kualitas

| # | Nama Fitur | Rumus / Arti |
| ---: | :--- | :--- |
| 28 | `atr` | Wilder ATR (`period=14`) |
| 29 | `atr_bps` | `(atr / max(close, EPS)) * 10_000.0` |
| 30 | `is_l2_proxy` | `1.0` bila `obi`/`absorption_score` memakai proxy volume/taker delta, `0.0` bila L2 asli |
| 31 | `is_oi_proxy` | `1.0` bila `oi_pct_change` memakai fallback netral, `0.0` bila OI asli |
| 32 | `warmup_complete` | `1.0` setelah `bar_index + 1 >= max(ema_slow, adx_period*2, bb_period, atr_period*2, 21)`, else `0.0` |
