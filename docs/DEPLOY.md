# DEPLOY.md — Panduan Deploy VPS AWS Tokyo (`t3.micro`, RAM 1 GB)

> **Peringatan Risiko (`P5 = NO-GO`):**
> VPS ini hanya untuk **shadow run `paper`** atau **uji teknis Binance Demo/Testnet**.
> **Jangan pernah mengaktifkan real money** sebelum siklus riset baru memperoleh status **`GO`** pada holdout baru dan seluruh item di [PRELIVE_CHECKLIST.md](file:///c:/Users/FUJITSU/Documents/VPS_klopi/opt/scalper-bot/docs/PRELIVE_CHECKLIST.md) dicentang oleh user.

---

## 1. Arsitektur Decoupled (Wajib untuk `t3.micro` 1 GB RAM)
- **VPS (`ap-northeast-1`, Ubuntu 24.04 LTS, `t3.micro`, 1 GB RAM, swap 2 GB):**
  - Hanya menjalankan **`scalper-live`** (`docker-compose.yml`, default `TRADING_MODE=paper`) dan **`recorder`** (`docker/docker-compose.research.yml`) secara terpisah.
  - **DILARANG** menjalankan compile Rust (`cargo build`), download data historis, backtest, atau training LightGBM/ONNX di VPS (`AGENTS.md` #6).
- **Mesin riset lokal / CI:**
  - Build image Docker (`scalper-bot-scalper-live`), tarik arsip Parquet dari VPS, jalankan backtest/training, ekspor `*.onnx` + `*.meta.json`, lalu kirim ke VPS.

---

## 2. Firewall / Security Group
- **Buka hanya SSH (`22/tcp`)** dari IP Anda.
- **Jangan pernah** membuka port `8080` (Control Plane) atau `8008` (Dashboard UI) ke `0.0.0.0/0`. Keduanya terikat ketat ke `127.0.0.1` dan diakses hanya melalui SSH tunnel.

---

## 3. Siapkan Swap 2 GB (Mencegah OOM pada RAM 1 GB)
```bash
sudo fallocate -l 2G /swapfile
sudo chmod 600 /swapfile
sudo mkswap /swapfile
sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
echo 'vm.swappiness=10' | sudo tee /etc/sysctl.d/99-scalper-swap.conf
sudo sysctl --system
free -h
```

---

## 4. Sinkronisasi Waktu dengan `chrony` (Wajib untuk Binance API)
Signed request Binance gagal (`-1021`) bila selisih jam melebihi `recvWindow` (`5000 ms`):
```bash
sudo apt-get update && sudo apt-get install -y chrony
sudo systemctl enable --now chrony
chronyc tracking
```
Pastikan `System time` offset berada jauh di bawah `100 ms`.

---

## 5. Instalasi Docker Engine & Compose v2
```bash
sudo apt-get update
sudo apt-get install -y ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
  https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
sudo usermod -aG docker "$USER"
```
Logout dan login ulang agar grup `docker` aktif, lalu verifikasi dengan `docker compose version`.

---

## 6. Setup Repo & `config/.env`
```bash
git clone <REPO_URL> /opt/scalper-bot
cd /opt/scalper-bot
cp config/.env.example config/.env
chmod 600 config/.env
```
Isi di `config/.env` (jangan pernah di-commit!):
- `TRADING_MODE=paper` *(default; ubah ke `demo` hanya untuk uji Binance Demo/Testnet)*
- `CONTROL_API_TOKEN=<string acak minimal 32 karakter>` (`openssl rand -hex 32`)
- `DASHBOARD_USERNAME=<username>` & `DASHBOARD_PASSWORD=<password kuat>`
- `CONTROL_API_HOST_PORT=8080`
- `DASHBOARD_HOST_PORT=8008` *(default agar tidak bentrok dengan layanan di port `8000`)*
- `TELEGRAM_BOT_TOKEN` & `TELEGRAM_ALLOWED_CHAT_IDS` *(opsional)*

---

## 7. Build di Lokal/CI, Kirim Image ke VPS, dan Jalankan
Karena `t3.micro` hanya memiliki RAM 1 GB, **build image di mesin lokal/CI**:
```bash
# Di mesin lokal:
docker compose build
docker save scalper-bot-scalper-live:latest | gzip > scalper-live.tar.gz
scp scalper-live.tar.gz ubuntu@<VPS_IP>:/tmp/

# Di VPS:
docker load < /tmp/scalper-live.tar.gz
rm -f /tmp/scalper-live.tar.gz
cd /opt/scalper-bot
docker compose --env-file config/.env up -d --no-build
docker compose --env-file config/.env ps   # pastikan status: (healthy)
```

Menjalankan **recorder** terpisah (juga tanpa compile berat bila image sudah di-load/push dari lokal):
```bash
cd /opt/scalper-bot
docker compose -f docker/docker-compose.research.yml up -d --no-build recorder
```
Pantau pemakaian RAM dan disk:
```bash
docker stats --no-stream
df -h /
```

---

## 8. Akses Dashboard & Control Plane via SSH Tunnel
Dari laptop lokal:
```bash
ssh -i "your-secret.pem" -N -L 8080:127.0.0.1:8080 -L 8008:127.0.0.1:8008 ubuntu@<VPS_IP>
```
- Dashboard UI: `http://127.0.0.1:8008` (login dengan `DASHBOARD_USERNAME` / `DASHBOARD_PASSWORD`).
- Control Plane API: `http://127.0.0.1:8080` (wajib header `Authorization: Bearer <CONTROL_API_TOKEN>`).

---

## 9. Alur Tarik Data Parquet & Hot Reload Model `.onnx`
1. **Tarik rekaman Parquet dari VPS ke mesin riset lokal:**
   ```bash
   rsync -avz -e "ssh -i your-secret.pem" ubuntu@<VPS_IP>:/opt/scalper-bot/data/market/ ./data/market/
   ```
2. **Latih & evaluasi di mesin riset lokal** (jangan di VPS):
   - Verifikasi parity LightGBM vs ONNX `<= 1e-5`.
   - Hasilkan `models/active/{trend,reversal,regime}.{onnx,meta.json}` baru.
3. **Kirim model baru ke VPS:**
   ```bash
   scp -i your-secret.pem models/active/*.onnx models/active/*.meta.json ubuntu@<VPS_IP>:/opt/scalper-bot/models/active/
   ```
4. **Hot reload atomik tanpa restart WebSocket:**
   ```bash
   curl -X POST http://127.0.0.1:8080/reload \
     -H "Authorization: Bearer $CONTROL_API_TOKEN" \
     -H "Content-Type: application/json" \
     -d '{"reload_config": true, "reload_models": true}'
   ```
   Bila model/config tidak valid, engine menolak (`HTTP 422`) dan versi lama tetap aktif.

---

## 10. Laporan Harian Shadow Run (Dijalankan di Mesin Riset Lokal)
```bash
python -m scalper_research.shadow_report.daily_report \
  --date $(date -u +%Y-%m-%d) \
  --sqlite-db data/state.db \
  --gaps-dir data/market/reports \
  --backtest-report data/reports/p5_holdout_report.json
```
Output tersimpan di `data/reports/shadow/daily_report_YYYY-MM-DD.{md,json}`.
