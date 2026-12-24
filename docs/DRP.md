# Development Requirements Plan (DRP): AI Crypto Fast Scalper

Dokumen ini merupakan panduan teknis terstruktur untuk membangun sistem **AI Trading Fast Scalper** pada pasar **Crypto Perpetual Futures** (Binance / Bybit / OKX) dengan prioritas utama pada kecepatan eksekusi *entry/close order* (*ultra-low latency*). Seluruh bagian ditata ulang mengikuti alur pengembangan (*end-to-end development lifecycle*).

---

## 1. Tujuan, Fokus Utama & Prinsip Desain
Membangun sistem *automated fast scalping* yang:
* **Berorientasi Latensi Rendah (*Ultra-Low Latency*):** Meminimalkan waktu *tick-to-trade* agar *edge* matematis tidak tergerus *slippage* atau kehilangan antrean harga.
* **Efisien terhadap Friksi:** Mengelola secara ketat *Maker/Taker fee*, *Funding Rate*, dan *queue position*.
* **Tervalidasi & Aman:** Menguji strategi melalui *backtest* multi-window (*walk-forward*) dan *papertrade* sebelum masuk ke modal riil, disertai mekanisme *Kill-Switch* dan *Control Plane* penuh.

---

## 2. Arsitektur Tech Stack & Struktur Direktori

### 2.1 Pemetaan Arsitektur Tech Stack
Untuk menyeimbangkan **kecepatan eksekusi (< 7 ms *internal processing*)** dan **kemudahan riset AI**, sistem dipisah menjadi dua jalur (*decoupled*): **Hot Path** (eksekusi *live*) dan **Cold Path** (riset, *backtest*, dan *training*).

| Komponen / Lapisan | Teknologi Rekomendasi | Alasan Teknis & Peran |
| :--- | :--- | :--- |
| **Live Execution Engine (*Hot Path*)** | **Rust** (atau **Go** untuk MVP lebih cepat) + `tokio` | Bebas *Garbage Collector pause* (Rust) dan tanpa *GIL*. Stabil memproses ribuan *tick/orderbook* per detik & menembakkan WS Order API. |
| **Research, Backtest & Training (*Cold Path*)** | **Python 3.11+**, `Polars`, `Numba` | Ekosistem AI matang. `Polars` (berbasis Rust) jauh lebih cepat dari `Pandas` untuk jutaan baris data *tick* historis. |
| **AI Model & Inference Runtime** | **LightGBM / XGBoost / TCN (PyTorch)** $\rightarrow$ **ONNX Runtime** | Inferensi lokal di dalam Rust (`ort`) memakan waktu `< 1–3 ms` tanpa memanggil server Python terpisah. |
| **Internal Messaging / IPC** | **ZeroMQ (TCP/IPC)** atau **Shared Memory / Local WS** | Menghubungkan modul internal dengan latensi sub-milidetik. |
| **Time-Series Database** | **ClickHouse** / **QuestDB** (Riset) & **SQLite WAL** (State lokal) | Kompresi tinggi & cepat untuk *query* jutaan baris *tick* historis; SQLite WAL ringan untuk *trade journal* di dalam *live container*. |
| **Exchange Connectivity** | **Native WebSocket API** (Binance/Bybit/OKX) | Koneksi persisten untuk *data feed* (L2 Depth, AggTrades) dan *order execution* (menghilangkan *overhead* REST TLS handshake). |
| **Monitoring & Dashboard** | **Grafana + Prometheus** / **FastAPI + Lightweight Charts** | Memantau latensi *tick-to-trade (p50/p95/p99)*, *Bot Control*, dan *Interactive Trade Replay*. |
| **Deployment & Infrastruktur** | **Docker** di **AWS Tokyo (`ap-northeast-1`)** / Singapore (`ap-southeast-1`) | *Co-location* dekat dengan *matching engine* bursa (rata-rata RTT `< 2–5 ms`). |

### 2.2 Struktur Direktori Proyek (Monorepo Layout)
```text
ai-crypto-fast-scalper/
├── config/                          # Pusat konfigurasi & manajemen multi-asset
│   ├── .env                         # [GITIGNORED] API Keys, Secret, Passphrase, Control Token, Telegram Token
│   ├── .env.example                 # Template variabel environment (aman untuk di-commit)
│   ├── assets.yaml                  # Daftar multi-asset (BTC, ETH, SOL), leverage, max notional, override strategi
│   ├── strategies.yaml              # Parameter Follow the Trend & Reversal (threshold P, ATR mult, EMA/BB)
│   ├── risk.yaml                    # Daily max drawdown, consecutive loss cooldown, slippage cap
│   └── logging.yaml                 # Level log (DEBUG/INFO/ERROR), format JSON, rotasi file
│
├── engine/                          # [HOT PATH] Live Execution Engine (Rust / Go)
│   ├── Cargo.toml                   # (atau go.mod)
│   └── src/
│       ├── main.rs                  # Entry point, signal handler, & orchestrator
│       ├── connectors/              # WS L2 Orderbook, AggTrades, & WS Order API
│       │   ├── mod.rs
│       │   └── mt5_bridge.rs        # [FUTURE] Slot integrasi MT5 (Forex/XAUUSD)
│       ├── ring_buffer/             # In-memory ring buffer per aset (multi-asset)
│       ├── features/                # Kalkulasi indikator & microstructure (OBI, CVD) inkremental
│       ├── inference/               # Loader & runner ONNX Runtime lokal (< 3 ms)
│       ├── oms/                     # Order Management System, pre-computed sizing, & papertrade simulator
│       ├── risk/                    # Pre-trade risk check & hard kill-switch
│       └── control/                 # Control Plane API (start/stop/reload/monitor/debug)
│
├── research/                        # [COLD PATH] Riset, Backtest & AI Training (Python)
│   ├── pyproject.toml
│   ├── data_pipeline/               # Downloader & normalizer data ke ClickHouse/QuestDB
│   ├── backtest/                    # Event-driven backtester dengan n Time Windows (Walk-Forward)
│   ├── training/                    # Pipeline training Trend, Reversal, & Regime Detector
│   └── export/                      # Konversi model terlatih ke format .onnx
│
├── models/                          # Artefak model AI
│   ├── active/                      # Model aktif (trend.onnx, reversal.onnx, regime.onnx)
│   └── archive/                     # Versi sebelumnya untuk rollback cepat
│
├── ui/                              # Dashboard lokal ringan (Control, Monitoring, Trade Replay)
├── data/                            # Volume persisten (SQLite WAL state, logs, trade journal)
├── docker/                          # Dockerfile (multi-stage), docker-compose.yml, supervisord.conf
├── .gitignore                       # Wajib memblokir config/.env, data/, & artefak besar
└── README.md
```

---

## 3. Konfigurasi Keamanan API Key & Multi-Asset

### 3.1 Keamanan API Key (`config/.env`)
* **Isolasi Kredensial:** Seluruh API Key, Secret, Passphrase, dan *Control API Token* wajib disimpan di `config/.env` (diblokir di `.gitignore`) dan disuntikkan ke runtime melalui `env_file` Docker. Dilarang menyimpan kredensial di file YAML atau *hardcode*.
* **Prinsip *Least Privilege*:** Pada sisi bursa, aktifkan hanya izin **Read** dan **Futures Trading**. Matikan izin **Withdrawal** dan aktifkan **IP Whitelist** khusus IP VPS produksi.

### 3.2 Konfigurasi Multi-Asset (`config/assets.yaml`)
Memungkinkan pengelolaan banyak pair kripto secara bersamaan serta penambahan/penonaktifan aset tanpa mengubah kode sumber:
```yaml
assets:
  - symbol: "BTCUSDT"
    enabled: true
    leverage: 10
    max_notional_usd: 1000
    strategy_override: "auto"   # auto (ikut Regime Detector) | trend | reversal
  - symbol: "ETHUSDT"
    enabled: true
    leverage: 10
    max_notional_usd: 500
    strategy_override: "trend"
  - symbol: "SOLUSDT"
    enabled: false
    leverage: 5
    max_notional_usd: 300
    strategy_override: "reversal"
```

---

## 4. Desain Strategi AI & Validasi Backtest (*Cold Path*)

### 4.1 Spesifikasi Strategi AI (Full Microstructure)

#### A. Follow the Trend (Momentum Scalping)
* **Konsep:** Menangkap akselerasi tren mikro searah tekanan *orderflow* dan keluar saat momentum melemah.
* **Feature Set:** EMA Ribbon (9, 21, 50), kemiringan (*slope*) VWAP, ADX, ROC, Volume Spike Ratio, **Orderbook Imbalance (OBI)**, **Cumulative Volume Delta (CVD)**, dan perubahan *Open Interest (OI)*.
* **Aturan Eksekusi:**
  * Entry jika $P > \text{threshold}$ (misal $> 0.70$) menggunakan **IOC / Market** atau *aggressive limit*.
  * Exit cepat menggunakan *Dynamic Trailing Stop* berbasis ATR atau saat OBI/CVD berbalik arah drastis.

#### B. Reversal (Mean Reversion / Liquidity Sweep)
* **Konsep:** Menangkap pantulan cepat setelah *overextension*, *stop hunt* (*liquidity sweep*), atau penyerapan likuiditas (*absorption*).
* **Feature Set:** Jarak dari Bollinger Bands ($2.5\sigma - 3\sigma$), Z-Score harga, divergensi harga vs RSI/CVD, *exhaustion wick ratio* dengan volume tinggi, **Absorption di dinding Orderbook (Bid/Ask Wall)**, dan *Funding Rate* ekstrem.
* **Aturan Eksekusi:**
  * Entry menggunakan **Post-Only Limit Order** demi *maker fee*.
  * Wajib **Hard Stop-Loss ketat di sisi exchange (`reduceOnly=true`)**.
  * Target exit cepat ke area *mean* (EMA 20 / VWAP).

### 4.2 Sistem Backtest: *n* Time Windows (Walk-Forward Validation)

| Komponen Backtest | Spesifikasi Teknis |
| :--- | :--- |
| **Segmentasi *n* Windows** | Data historis dipecah menjadi *n* rezim spesifik: *Bull Run Trending*, *Liquidation Crash*, *Sideways/Choppy Range*, dan *High-Volatility News*. |
| **Walk-Forward Optimization** | Setiap *window* dibagi menjadi *In-Sample* (training AI) dan *Out-of-Sample* (uji buta/OOS) secara bergeser (*rolling*). |
| **Model Friksi Realistis** | Menyertakan **Maker/Taker Fee**, **Funding Fee** (per 8 jam), simulasi antrean *limit order* (*queue position*), dan **Dynamic Slippage**. |
| **Metrik Evaluasi** | Win Rate, Profit Factor, Expectancy per Trade, Max Drawdown (MDD), Sharpe/Sortino Ratio, dan *Average Hold Time*. |

---

## 5. Spesifikasi Execution Engine (*Hot Path*) & Anggaran Latensi

Total waktu pemrosesan internal dari data masuk hingga perintah order keluar (**Tick-to-Trade Internal**) ditargetkan **< 7 ms** (di luar latensi jaringan ke bursa):

1. **Data Parsing & Ring Buffer (`< 1 ms`):** Aliran *Orderbook L2 (10–20 level)* dan *AggTrades* di-*parse* langsung ke *in-memory ring buffer* tanpa menyentuh disk.
2. **Feature Engineering In-Memory (`< 2 ms`):** Kalkulasi indikator dan *microstructure* secara inkremental (*rolling update*).
3. **AI Inference (`< 3 ms`):** Eksekusi model ONNX lokal untuk menghasilkan *probability score* ($P_{buy} / P_{sell}$).
4. **Pre-computed Risk Check & Serialization (`< 1 ms`):** *Sizing*, batas margin, dan SL/TP dihitung sebelumnya; *payload* JSON langsung dikirim via **WebSocket Order API**.
5. **Asynchronous Local State:** Tidak memblokir *tick* berikutnya untuk menunggu balasan REST; sinkronisasi posisi berjalan asinkron via *User Data Stream*.

### Mekanisme *Fast Entry & Fast Close*
* **WebSocket Execution API (Bukan REST):** Wajib menggunakan koneksi WebSocket persisten untuk *entry*, *cancel*, dan *close order*.
* **Atomic Exit / Hard Stop di Sisi Exchange:** Memasang *Stop-Loss* langsung di server bursa (`reduceOnly=true`) atau *Cancel-Replace* instan.
* **Tipe Order Berbasis Urgensi:**
  * **Post-Only (Limit):** Untuk *Reversal* atau *entry* sabar demi *maker fee* (dengan opsi *auto-chase* terbatas).
  * **IOC (Immediate-or-Cancel) / Market:** Untuk *Emergency Close* atau *Follow the Trend* saat momentum meledak.

---

## 6. Requirement Bot Control Plane, Monitoring & Risk

### 6.1 Spesifikasi Bot Control Plane (API Lokal / CLI / Telegram)
Seluruh *endpoint* wajib dilindungi *Bearer Token* dari `config/.env`.

| Perintah / Endpoint | Perilaku Teknis |
| :--- | :--- |
| **Start (`POST /start`)** | Membuka koneksi WebSocket *feed* & *order API*, memuat model `.onnx` aktif, sinkronisasi posisi awal, dan mengaktifkan *trading loop*. |
| **Graceful Stop (`POST /stop`)** | Menghentikan *entry* baru, membatalkan *pending limit order*, dengan opsi membiarkan posisi aktif sampai TP/SL atau menutup semua. |
| **Emergency Kill (`POST /kill`)** | Menembakkan perintah **IOC / Market Reduce-Only** ke seluruh posisi terbuka secara paralel, membatalkan semua order, lalu menghentikan engine. |
| **Hot Reload (`POST /reload`)** | Membaca ulang `assets.yaml`, `strategies.yaml`, `risk.yaml`, atau mengganti model `.onnx` di memori **tanpa memutus WebSocket** maupun *state* posisi aktif. |
| **Monitor (`GET /status`, `/metrics`)** | Menampilkan *heartbeat*, daftar aset aktif, *unrealized PnL*, **Tick-to-Trade Latency (p50/p95/p99)**, *fill ratio*, CPU/RAM, dan status *circuit breaker*. |
| **Debug (`POST /debug`)** | Mengubah level log secara *real-time* (`INFO` $\rightarrow$ `DEBUG`) per *symbol* tertentu dan menyediakan *dump* *ring buffer*, skor AI, serta *payload* JSON terakhir. |

### 6.2 Core Fitur Wajib & Risk Guardrails
1. **Papertrade Engine (Forward Testing):** Simulasi eksekusi di data WebSocket *live* (atau *testnet*) dengan perhitungan *queue position* dan *slippage*.
2. **Market Regime Detector (AI Router):** Mendeteksi kondisi *Trending* / *Ranging* / *Extreme Volatility* untuk mengaktifkan strategi yang tepat atau berhenti (*Flat*).
3. **Risk Management & Kill-Switch:** *Daily Max Drawdown Limit*, *Consecutive Loss Cooldown*, dan *Dynamic Position Sizing* berbasis ATR / *Fractional Kelly*.
4. **Latency & Slippage Monitor:** Melacak **Tick-to-Trade Latency (p50, p95, p99)** serta **Adverse Selection / Fill Ratio** (*missed fill* vs langsung kena SL).
5. **Interactive Trade Replay & Post-Mortem:** Visualisasi *candlestick*, titik *entry/exit*, nilai indikator, dan *confidence score* AI.

---

## 7. Strategi Deployment & Evaluasi 1 Docker Container

### 7.1 Kelayakan Menggunakan 1 Docker Container
**Sangat memungkinkan dan direkomendasikan untuk fase MVP / Papertrade / Live skala 1 VPS** menggunakan pola **Multi-Stage Dockerfile** + `supervisord`:
* **Build Stage:** Mengompilasi *Live Engine* (Rust/Go) menjadi *binary* tunggal.
* **Runtime Stage:** Menjalankan *binary engine*, *Control Plane API*, dan *logger* ringan (menggunakan **SQLite WAL** untuk jurnal lokal).
* **Keunggulan:** Sangat mudah di-*deploy*, latensi IPC sangat rendah (`localhost` / *Unix Domain Socket*).
* **Batasan Wajib (Aturan Emas):** **Jangan pernah** menjalankan proses berat (*tick data download*, *n time windows backtest*, atau *AI training*) di dalam kontainer *live* yang sama agar tidak mengganggu CPU/RAM *Hot Path*. Latih model di mesin/kontainer terpisah, salin file `.onnx` ke `models/active/`, lalu panggil `POST /reload`.

### 7.2 Kapan Beralih ke Multi-Container?
Beralih ke `docker-compose` multi-container ketika skala membesar dan Anda membutuhkan isolasi penuh antara **Live Engine**, **ClickHouse/QuestDB**, dan **Grafana** pada server berbeda.

---

## 8. Roadmap Pengembangan & Backlog Ekspansi

### Fase Pengembangan Utama
1. **Fase 1: Setup Proyek & Data Pipeline** — Inisialisasi struktur monorepo, konfigurasi `config/.env` & `assets.yaml`, setup VPS (AWS Tokyo), database riset, dan *recorder* WebSocket L2 + AggTrades.
2. **Fase 2: Research & Backtest Engine (*n* Time Windows)** — Membangun *event-driven backtester* (Python + Polars) lengkap dengan simulasi *fee*, *funding*, *queue position*, dan *slippage*.
3. **Fase 3: Pemodelan AI & Ekspor ONNX** — Melatih model *Follow the Trend*, *Reversal*, dan *Regime Detector*, lalu ekspor ke `models/active/*.onnx`.
4. **Fase 4: Live Low-Latency Engine & Control Plane** — Membangun *Hot Path* (Rust/Go), *WebSocket Order API*, *Papertrade Engine*, *Risk Kill-Switch*, dan *Control API* (`start/stop/kill/reload/monitor/debug`), lalu kemas ke dalam **1 Docker Container**.
5. **Fase 5: Shadow Live & Optimasi** — Menjalankan *papertrade* minimal 2–4 minggu untuk memvalidasi latensi p99 dan *fill ratio* sebelum mempertimbangkan modal riil kecil.

### Backlog / Ekspansi Masa Depan
1. **Integrasi Multi-Market: MT5 Bridge (Forex / XAUUSD):** Memasang *adapter* `mt5_bridge` (*Unified Adapter Pattern*) Python/Rust $\leftrightarrow$ MQL5 (ZeroMQ/WS) di Windows VPS dekat server broker (LD4/NY4), lengkap dengan mode fitur non-L2 (*Tick Arrival Speed*, *Spread Expansion*, *Economic Calendar Filter*) dan *sizing* berbasis *Lot/Pip Value*.
2. **Auto-Retraining Pipeline:** Penjadwalan ulang *training* otomatis saat *Feature Drift Monitor* mendeteksi penurunan *win-rate* di bawah batas *out-of-sample*.