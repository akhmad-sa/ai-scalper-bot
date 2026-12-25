# DEPLOY_AWS_TOKYO.md — Panduan Deploy VPS AWS Tokyo (`ap-northeast-1`)

> **Peringatan Risiko (`P5 = NO-GO`):**
> Panduan ini disiapkan untuk **uji teknis `paper` / Binance Demo/Testnet** dan kesiapan operasional masa depan. **Jangan aktifkan akun riil** sebelum siklus riset baru memperoleh status **`GO`** pada holdout baru.

---

## 1. Spesifikasi Minimum VPS
- Region: **AWS Tokyo (`ap-northeast-1`)** (co-location dekat matching engine Binance Futures, target RTT `< 2–5 ms`).
- Instance: `c7i.large` atau `t3.medium` (2 vCPU, 4 GB RAM, SSD GP3 >= 30 GB).
- OS: Ubuntu 24.04 LTS.
- Firewall / Security Group: **hanya buka port SSH (`22`)** dari IP Anda. Jangan pernah membuka port `8080` (Control Plane) atau `8000` (Dashboard) ke internet publik.

## 2. Sinkronisasi Jam (NTP — Wajib!)
Signed request Binance gagal (`-1021`) bila selisih jam melebihi `recvWindow` (`5000 ms`):
```bash
sudo timedatectl set-ntp true
chronyc tracking
```

## 3. Setup Repo & Kredensial (`config/.env`)
```bash
git clone <REPO_URL> ai-crypto-fast-scalper
cd ai-crypto-fast-scalper
cp config/.env.example config/.env
chmod 600 config/.env
```
Isi di `config/.env`:
- `TRADING_MODE=paper` *(default; ubah ke `demo` hanya untuk uji Binance Demo/Testnet)*.
- `CONTROL_API_TOKEN=<string acak minimal 32 karakter>` (contoh: `openssl rand -hex 32`).
- `DASHBOARD_USERNAME=<username login dashboard>` dan `DASHBOARD_PASSWORD=<password kuat>`.
- `DASHBOARD_HOST_PORT=8008` *(default agar tidak bentrok dengan servis lokal di port `8000`)*.
- `TELEGRAM_ALLOWED_CHAT_IDS=<chat_id anda>` (opsional).
- Pada dashboard bursa (saat uji Demo/Testnet): **matikan izin Withdrawal**, aktifkan **IP Whitelist**.

## 4. Menjalankan Kontainer Live (Terisolasi dari Riset)
```bash
docker compose up -d --build
docker compose ps   # pastikan status: (healthy)
```

Akses dashboard & Control Plane secara aman dari laptop melalui **SSH tunnel**:
```bash
ssh -L 8008:127.0.0.1:8008 -L 8080:127.0.0.1:8080 ubuntu@<VPS_IP>
```
Buka `http://127.0.0.1:8008` di browser lokal lalu masuk dengan `DASHBOARD_USERNAME` / `DASHBOARD_PASSWORD`.

## 5. Menjalankan Recorder Riset di Mesin / Kontainer Terpisah
**Jangan** jalankan download data, backtest, atau training di dalam `scalper-live` (`AGENTS.md` #6).
Gunakan VPS terpisah (atau compose riset terpisah bila CPU/RAM longgar):
```bash
docker compose -f docker/docker-compose.research.yml up -d --build recorder
```

## 6. Hot Reload Model / Config
1. Latih model baru di mesin riset terpisah, verifikasi parity `<= 1e-5`.
2. Salin `*.onnx` dan `*.meta.json` ke `models/active/`.
3. Panggil:
   ```bash
   curl -X POST http://127.0.0.1:8080/reload \
     -H "Authorization: Bearer $CONTROL_API_TOKEN" \
     -H "Content-Type: application/json" \
     -d '{"reload_config": true, "reload_models": true}'
   ```

## 7. Prosedur Darurat (`POST /kill`)
```bash
curl -X POST http://127.0.0.1:8080/kill \
  -H "Authorization: Bearer $CONTROL_API_TOKEN"
```
Perintah ini membatalkan seluruh order terbuka, menutup seluruh posisi (`reduceOnly=true`), dan mengunci engine (`killed=true`).
