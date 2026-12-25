# EXCHANGE_NOTES.md — Verifikasi Dokumentasi Resmi Binance USDⓈ-M Futures

Tanggal verifikasi: **`2026-12-25`** *(diperbarui saat persiapan P2)*
Sumber resmi utama: [Binance Developer Docs — USDS-M Futures](https://developers.binance.com/docs/derivatives/usds-margined-futures)
Arsip data publik: [Binance Public Data Vision](https://data.binance.vision/)

> **Catatan kehati-hatian (sesuai Larangan Keras #4 di `AGENTS.md`):**
> Informasi di bawah diverifikasi dari dokumentasi resmi Binance melalui pencarian web pada `2026-12-24`. Untuk halaman yang memiliki perbedaan kecil antar versi REST/WS/Demo (ditandai `[VERIFIKASI ULANG DI P2/P7]`), wajib dicek ulang langsung terhadap halaman resmi `developers.binance.com` dan respons aktual dari endpoint testnet/demo sebelum kode final di-merge.

---

## 1. Environment & Base URL (Production vs Testnet / Demo)

| Layanan | Production | Testnet / Demo Trading | Catatan |
| :--- | :--- | :--- | :--- |
| **REST API** | `https://fapi.binance.com` | `https://demo-fapi.binance.com` *(referensi legacy: `https://testnet.binancefuture.com`)* | Dokumentasi terbaru mengarahkan USDS-M Futures Testnet ke lingkungan **Demo Trading** (`demo-fapi`). |
| **WebSocket Market/User Streams** | `wss://fstream.binance.com` + routed path | `wss://demo-fstream.binance.com` + routed path | Lihat Bagian 2 untuk pemisahan `/public`, `/market`, `/private`. |
| **WebSocket Order API (`ws-fapi`)** | `wss://ws-fapi.binance.com/ws-fapi/v1` | `wss://testnet.binancefuture.com/ws-fapi/v1` | **`[VERIFIKASI ULANG DI P7]`**: Pastikan URL `ws-fapi` aktif & kompatibel dengan API key dari dashboard Demo Trading (serta apakah ada host `demo-ws-fapi` baru). |
| **Arsip Data Historis Publik** | `https://data.binance.vision/` | — | Path USDⓈ-M Futures: `data/futures/um/{daily,monthly}/{aggTrades,klines,bookDepth}/<SYMBOL>/...` dan **`data/futures/um/monthly/fundingRate/<SYMBOL>/<SYMBOL>-fundingRate-<YYYY-MM>.zip`** (*fundingRate hanya tersedia bulanan, tidak ada harian*). Tiap `.zip` memiliki file pendamping `.CHECKSUM`. |

Sumber:
- Portal resmi: `https://developers.binance.com/docs/derivatives/usds-margined-futures`
- General Info (REST/Demo): `https://developers.binance.com/docs/derivatives/usds-margined-futures/general-info`
- WebSocket API General Info: `https://developers.binance.com/docs/derivatives/usds-margined-futures/websocket-api-general-info`
- Public Data Vision: `https://data.binance.vision/`

---

## 2. Market Streams (Pemisahan Routed Base Path)

**Perubahan penting:** URL lama tanpa routing (`wss://fstream.binance.com/ws` dan `wss://fstream.binance.com/stream`) **dimatikan pada `2026-04-23`**.

| Kategori | Base Path | Contoh Stream yang Digunakan Proyek | Mode Koneksi |
| :--- | :--- | :--- | :--- |
| **Public** (data buku order frekuensi tinggi) | `wss://fstream.binance.com/public` | `{symbol}@depth@100ms` *(diff depth)*, `{symbol}@depth20@100ms` *(partial)* | `/public/ws/<streamName>` atau `/public/stream?streams=<s1>/<s2>` |
| **Market** (data pasar reguler) | `wss://fstream.binance.com/market` | `{symbol}@aggTrade`, `{symbol}@markPrice` | `/market/ws/<streamName>` atau `/market/stream?streams=<s1>/<s2>` |
| **Private** (User Data Stream) | `wss://fstream.binance.com/private` | `ORDER_TRADE_UPDATE`, `ALGO_UPDATE`, `ACCOUNT_UPDATE` | `/private/ws/<listenKey>` atau `/private/ws?listenKey=<listenKey>&events=...` |

Perilaku & aturan penting:
- Koneksi tanpa path (`/public`, `/market`, `/private`) default hanya ke tier **Public**; subscribe stream `/market` atau `/private` pada koneksi `/public` atau unrouted **gagal diam-diam tanpa error** (data tidak pernah dikirim).
- Kecepatan update diff book depth (`{symbol}@depth@{updateSpeed}`): **`100ms`**, **`250ms`**, **`500ms`**. **`0ms` tidak didukung** pada stream publik.
- **Open Interest (`OI`)**: **tidak ada** WebSocket stream native untuk USDS-M Futures. Gunakan polling REST `GET /fapi/v1/openInterest?symbol=<SYMBOL>` (IP weight: `1`), atau histori `/futures/data/openInterestHist`.
- **Aturan sinkronisasi local order book (diff depth):**
  1. Buka koneksi WS depth dan langsung buffer semua event (`U`, `u`, `pu`).
  2. Ambil snapshot REST `GET /fapi/v1/depth?symbol=<SYMBOL>&limit=<N>` (`lastUpdateId`).
  3. Buang event buffer dengan `u < lastUpdateId`.
  4. Event pertama yang diaplikasikan harus memenuhi: `U <= lastUpdateId` **dan** `u >= lastUpdateId`.
  5. Untuk setiap event berikutnya, wajib memenuhi **`pu == previous_u`**. Bila tidak sama, terjadi gap → resync ulang dari langkah 2.

### 2.1 Ringkasan Field Payload Stream Pasar (Data Publik P2)

- **`depthUpdate` (`/public` — `{symbol}@depth@{100ms|250ms|500ms}`):**
  - `e`: `"depthUpdate"`, `E`: event time (ms), `T`: transaction time (ms), `s`: symbol, `U`: first update ID, `u`: final update ID, `pu`: previous event's final update ID, `b`: bids `[[price, qty], ...]`, `a`: asks `[[price, qty], ...]`, `st`: symbol type (`1`=UM).
- **`aggTrade` (`/market` — `{symbol}@aggTrade`):**
  - `e`: `"aggTrade"`, `E`: event time (ms), `s`: symbol, `a`: aggregate trade ID, `p`: price (string), `q`: quantity (string), `f`: first trade ID, `l`: last trade ID, `T`: trade time (ms), `m`: buyer is maker (`true` = seller-initiated taker, `false` = buyer-initiated taker).
- **`markPriceUpdate` (`/market` — `{symbol}@markPrice@1s`):**
  - `e`: `"markPriceUpdate"`, `E`: event time (ms), `s`: symbol, `p`: mark price (string), `i`: index price (string), `P`: estimated settle price (string), `r`: funding rate (string), `T`: next funding time (ms), `st`: symbol type (`1`=UM).
- **`openInterest` (REST polling — `GET /fapi/v1/openInterest?symbol=<SYMBOL>`, weight `1`):**
  - `symbol`, `openInterest` (string), `time` (ms).

Batas WebSocket Market Streams:
- Maksimum **10 incoming messages per second** (termasuk `PING`, `PONG`, `SUBSCRIBE`, `UNSUBSCRIBE`). Pelanggaran → disconnect, berulang → IP ban.
- Maksimum **1.024 streams per koneksi** (naik dari batas lama 200).
- Masa aktif satu koneksi WS maksimum **24 jam** → siapkan *graceful reconnect* proaktif sebelum 24 jam.

Sumber:
- WebSocket Market Streams & General Info: `https://developers.binance.com/docs/derivatives/usds-margined-futures/websocket-market-streams`
- Local Order Book & Diff Depth Stream: `https://developers.binance.com/docs/derivatives/usds-margined-futures/websocket-market-streams/Diff-Book-Depth-Streams` *(cek sub-halaman "How to manage a local order book correctly" & changelog `2026-04-23` di portal)*
- Open Interest REST: `https://developers.binance.com/docs/derivatives/usds-margined-futures/market-data/rest-api/Open-Interest`

---

## 3. WebSocket Order API (`ws-fapi`)

- Endpoint production: `wss://ws-fapi.binance.com/ws-fapi/v1`
- Endpoint testnet: `wss://testnet.binancefuture.com/ws-fapi/v1` **`[VERIFIKASI ULANG DI P7]`**
- Format request: JSON frame dengan `id`, `method`, dan `params`.
- **Metode utama:**
  - `order.place` — menempatkan order reguler (`LIMIT`, `MARKET`).
  - `algoOrder.place` — menempatkan order kondisional/algo (lihat Bagian 4).
  - `algoOrder.cancel` — membatalkan order kondisional/algo.
  - `session.logon` — autentikasi sesi sekali per koneksi.
- **Aturan tanda tangan (signature) & format tipe data:**
  - Urutkan seluruh parameter (kecuali `signature`) secara alfabetis.
  - Bilangan bulat (`timestamp`, `recvWindow`) harus berupa **JSON integer**, bukan string.
  - Angka desimal (`price`, `quantity`, `triggerPrice`) harus berupa **JSON string**, bukan float.
- **Dukungan kunci API untuk `session.logon`:**
  - **`Ed25519`: DIDUKUNG** (setelah `session.logon` sukses, request berikutnya dapat menghilangkan `apiKey` dan `signature`).
  - **`HMAC-SHA256` & `RSA`: TIDAK DIDUKUNG** untuk `session.logon` (harus menyertakan `apiKey`, `timestamp`, `signature` pada setiap request).
- **Time in Force (`timeInForce`) relevan:**
  - **`GTX` (Good-Till-Crossing / Post-Only):** Hanya boleh menjadi maker; bila langsung cocok/cross buku order → ditolak dengan kode error **`-5022`** (tanpa masuk buku order).
  - **`IOC` (Immediate-or-Cancel):** Eksekusi instan semaksimal mungkin, sisanya dibatalkan.
- **Heartbeat & lifetime:** Server mengirim ping berkala (terdokumentasi tiap 3 menit, mengharapkan pong dalam 10 menit); koneksi valid maksimal **24 jam**.

Sumber:
- `https://developers.binance.com/docs/derivatives/usds-margined-futures/websocket-api-general-info`
- Sub-halaman Trade (`order.place`, `algoOrder.place`, `algoOrder.cancel`, `session.logon`) pada portal `https://developers.binance.com/docs/derivatives/usds-margined-futures`.

---

## 4. Algo Order Service (Order Kondisional sejak `2025-12-09`)

- Sejak **`2025-12-09`**, seluruh order kondisional/algo dipindahkan ke **Algo Order Service**. Pengiriman ke endpoint order biasa ditolak dengan error **`-4120`** (*Order type not supported for this endpoint*).
- **Tipe order yang didukung (`algoType: "CONDITIONAL"`):**
  - `STOP_MARKET`
  - `TAKE_PROFIT_MARKET`
  - `STOP`
  - `TAKE_PROFIT`
  - `TRAILING_STOP_MARKET`
- **Endpoint REST:**
  - Buat: `POST /fapi/v1/algoOrder`
  - Batal: `DELETE /fapi/v1/algoOrder`
  - Query open algo orders: `GET /fapi/v1/openAlgoOrders`
- **Method WebSocket API:**
  - Buat: `algoOrder.place`
  - Batal: `algoOrder.cancel`
- **Parameter kunci:**
  - `algoType`: `"CONDITIONAL"` (wajib)
  - `symbol`, `side`, `type`, `timestamp`, `apiKey` (dan `signature` bila belum `session.logon`)
  - `positionSide`: `BOTH` (One-Way), `LONG`, atau `SHORT` (Hedge Mode)
  - **`triggerPrice`** **`[VERIFIKASI ULANG DI P7]`**: Dokumentasi REST `POST /fapi/v1/algoOrder` memakai `triggerPrice`, sementara beberapa contoh/skema WS API/legacy masih menyebut `stopPrice`. Uji langsung payload terhadap testnet/demo sebelum mengunci struct Rust.
  - `quantity` + `reduceOnly` **ATAU** `closePosition=true` (keduanya *mutually exclusive*).
  - `workingType`: `MARK_PRICE` atau `CONTRACT_PRICE`
  - `priceProtect`: `true` / `false`
  - `callbackRate`: untuk `TRAILING_STOP_MARKET` (maks. `20`)
  - `clientAlgoId`: ID unik sisi klien (untuk idempotensi & cancel)
- **Perubahan event & filter terkait:**
  - Update status algo order dikirim lewat event **`ALGO_UPDATE`** di User Data Stream (status seperti `NEW`, `TRIGGERING`, `CANCELED`, `REJECTED`).
  - Event lama `CONDITIONAL_ORDER_TRIGGER_REJECT` tidak lagi berdiri sendiri (alasan reject dirutekan ke dalam `ALGO_UPDATE`).
  - Field `MAX_NUM_ALGO_ORDERS` dihapus dari `GET /fapi/v1/exchangeInfo`.
- **Rate limit:** `POST /fapi/v1/algoOrder` / `algoOrder.place` memiliki **IP weight = `0`**, namun menghitung **`1`** ke order rate limit (`10s` dan `1m`).

Sumber:
- Portal `https://developers.binance.com/docs/derivatives/usds-margined-futures` (bagian Change Log `2025-12-09`, Trade REST `New Algo Order`, dan WebSocket API `algoOrder.place` / `algoOrder.cancel`).

---

## 5. User Data Stream (`listenKey` & Event)

- **Endpoint WS Private:** `wss://fstream.binance.com/private/ws/<listenKey>` atau `wss://fstream.binance.com/private/ws?listenKey=<listenKey>&events=ORDER_TRADE_UPDATE`
- **Manajemen `listenKey` via REST** (header `X-MBX-APIKEY`):
  - `POST /fapi/v1/listenKey` — membuat key (berlaku **60 menit**); bila sudah ada, mengembalikan key aktif dan memperpanjang 60 menit.
  - `PUT /fapi/v1/listenKey` — keepalive (disarankan tiap 30 menit). Error **`-1125`** (*This listenKey does not exist*) berarti expired → buat ulang via `POST`.
  - `DELETE /fapi/v1/listenKey` — menutup stream dan membatalkan key.
- **Alternatif manajemen via WebSocket API:**
  - `userDataStream.start`
  - `userDataStream.ping`
  - `userDataStream.stop`
- **Event utama yang dipantau engine:**
  - `ORDER_TRADE_UPDATE` (order reguler: new, fill, partial fill, cancel)
  - `ALGO_UPDATE` (order kondisional/algo: new, triggering, cancel, reject)
  - `ACCOUNT_UPDATE` (saldo & posisi)

Sumber:
- `https://developers.binance.com/docs/derivatives/usds-margined-futures/user-data-streams`

---

## 6. Symbol Rules & Funding Info

- **`GET /fapi/v1/exchangeInfo`**: Filter wajib untuk pembulatan harga/kuantitas di hot path:
  - `PRICE_FILTER`: `minPrice`, `maxPrice`, `tickSize` → `(price - minPrice) % tickSize == 0`
  - `LOT_SIZE`: `minQty`, `maxQty`, `stepSize` → `(quantity - minQty) % stepSize == 0`
  - `MIN_NOTIONAL`: `price * quantity >= notional` (untuk `MARKET` order, bursa memakai harga referensi seperti mark price).
- **`GET /fapi/v1/fundingInfo`**: Mengembalikan simbol yang memiliki penyesuaian khusus (`fundingIntervalHours`, `adjustedFundingRateCap`, `adjustedFundingRateFloor`). Simbol tanpa penyesuaian khusus tidak selalu muncul di response ini (default interval standar 8 jam).
  - *Hasil verifikasi live `2026-12-25` (`https://fapi.binance.com/fapi/v1/fundingInfo`):* `BTCUSDT` dan `ETHUSDT` keduanya memiliki `fundingIntervalHours: 8`, `adjustedFundingRateCap: "0.00300"`, `adjustedFundingRateFloor: "-0.00300"`.

Sumber:
- `https://developers.binance.com/docs/derivatives/usds-margined-futures/general-info` & `market-data/rest-api/Exchange-Information` / `Get-Funding-Rate-Info`.

---

## 7. Rate Limits (Default Baseline)

| Jenis Limit | Nilai Default | Scope | Header Tracking / HTTP Error |
| :--- | :--- | :--- | :--- |
| **Request Weight** | **`2.400` / menit** | Per IP | `X-MBX-USED-WEIGHT-1M` |
| **Order Rate Limit (1m)** | **`1.200` / menit** | Per Akun / UID / Sub-account | `X-MBX-ORDER-COUNT-1M` |
| **Order Rate Limit (10s)** | **`300` / 10 detik** | Per Akun / UID / Sub-account | `X-MBX-ORDER-COUNT-10S` |
| **`GET /fapi/v1/depth` weight** | `limit 5/10/20/50` → `2`; `100` → `5`; `500` → `10`; `1000` → `20` | Per IP | `X-MBX-USED-WEIGHT-1M` |
| **`GET /fapi/v1/openInterest` weight** | **`1`** | Per IP | `X-MBX-USED-WEIGHT-1M` |
| **`POST /fapi/v1/algoOrder` / `algoOrder.place`** | IP weight **`0`**, Order limit **`1`** (10s & 1m) | Per Akun | `X-MBX-ORDER-COUNT-*` |
| **Penalti Limit** | HTTP **`429`** (Too Many Requests), HTTP **`418`** (IP Ban) | Per IP | Wajib backoff segera |

Sumber:
- `https://developers.binance.com/docs/derivatives/usds-margined-futures/general-info`

---

## 8. Fee & Funding Rate Baseline (VIP 0 USDⓈ-M Futures)

| Item | Nilai Baseline (VIP 0 Regular User) | Catatan |
| :--- | :--- | :--- |
| **Maker Fee** | **`0.02%` (2 bps)** | Order limit yang istirahat di buku order (`GTX` / Post-Only). *(Terkadang ada promo 0% maker pada pair tertentu seperti USDC — jangan diasumsikan untuk `BTCUSDT`.)* |
| **Taker Fee** | **`0.05%` (5 bps)** | Order `MARKET` / `IOC` yang mengambil likuiditas. |
| **Diskon BNB** | **`10%`** (opsional) | Bila membayar fee futures dengan saldo BNB. Rekomendasi backtest: hitung **tanpa** diskon agar konservatif. |
| **Round-Trip Baseline (tanpa slippage)** | Maker-Maker: `4 bps` · Maker-Taker: `7 bps` · Taker-Taker: `10 bps` | Friksi sangat menentukan untuk fast scalping! |
| **Funding Interval** | Standar **`8 jam`** (00:00, 08:00, 16:00 UTC) | Bisa berubah menjadi **`4 jam` atau `1 jam`** pada simbol tertentu/volatilitas ekstrem → selalu cek `GET /fapi/v1/fundingInfo`. |

Sumber:
- Halaman resmi Fee & Funding Binance Futures (diakses melalui portal `https://www.binance.com/en/fee/futureFee` & `https://developers.binance.com/docs/derivatives/usds-margined-futures` — `[VERIFIKASI ULANG DI P3]` untuk `BTCUSDT` terkini tepat sebelum backtest final).
