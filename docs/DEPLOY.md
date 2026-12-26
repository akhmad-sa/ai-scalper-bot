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
2. **Latih & evaluasi di mesin riset lokal (jangan di VPS):**
   - **Image riset ML lokal** (terpisah dari `scalper-live`, menggunakan `docker/Dockerfile.ml`):
     ```bash
     docker build -f docker/Dockerfile.ml -t scalper-ml:latest .
     ```
   - **Langkah A — Validasi baseline rule-based (P3, holdout terkunci):**
     Jalankan walk-forward rolling (dengan purge `max_hold_bars` + embargo `60` bar) tanpa menyentuh holdout final untuk memastikan data, fitur, fee/funding, dan metrik sehat:
     ```bash
     docker run --rm -v "$PWD:/work" -w /work/research scalper-ml:latest \
       python -m scalper_research.backtest.run_baseline \
         --config-dir /work/config \
         --historical-dir /work/data/historical \
         --output-dir /work/data/reports \
         --initial-equity 10000
     ```
     Output: `data/reports/p3_baseline_report.{md,json}`.
   - **Langkah B — Training LightGBM, kalibrasi, evaluasi OOS, & ekspor ONNX (P4):**
     Pipeline ini otomatis:
     1. Memakai **hanya research pool** (holdout final diblokir `enforce_holdout_guard`).
     2. Menghitung 32 fitur/flag `FEATURE_SPEC.md v1.0` secara kausal (tanpa look-ahead bias); `20` fitur numerik dipakai model (`MODEL_FEATURE_NAMES`).
     3. Membuat label **triple-barrier** yang sudah memasukkan fee & slippage (`max_hold_bars=30`):
        - `Trend`: taker entry/exit + `2.0 bps` slippage (`tp_atr_mult=2.0`, `sl_atr_mult=1.2`, `tp_cost_mult=2.5`, `sl_cost_mult=1.5`).
        - `Reversal`: maker entry / taker exit + `1.0 bps` slippage (`tp_atr_mult=1.5`, `sl_atr_mult=1.0`, `tp_cost_mult=2.5`, `sl_cost_mult=1.5`).
     4. Membagi setiap window IS secara kronologis: **`train 75%` + purge `30` bar + embargo `60` bar + `val 25%`**.
     5. Melatih 3 model LightGBM (`trend`, `reversal`, `regime`), melakukan **temperature scaling**, dan memilih threshold `P*` dari slice **validasi** (bukan OOS/holdout).
     6. Mengekspor ke `models/active/{trend,reversal,regime}.{onnx,meta.json}` (`opset=15`, `zipmap=False`, SHA-256, urutan fitur, temperatur, threshold, dan status proxy) dengan verifikasi **parity LightGBM vs ONNX `<= 1e-5`**.
     ```bash
     docker run --rm -v "$PWD:/work" -w /work/research scalper-ml:latest \
       python -m scalper_research.training.run_training \
         --config-dir /work/config \
         --historical-dir /work/data/historical \
         --models-dir /work/models/active \
         --reports-dir /work/data/reports \
         --initial-equity 10000 \
         --seed 42
     ```
     Output:
     - Artefak model: `models/active/{trend,reversal,regime}.{onnx,meta.json}`
     - Laporan OOS (`normal_1x` & `stress_2x`): `data/reports/p4_training_report.{md,json}`
   - **Langkah C — Verifikasi test & parity sebelum promosi:**
     ```bash
     docker run --rm -v "$PWD:/work" -w /work/research scalper-ml:latest \
       sh -c "ruff check . && ruff format --check . && PYTHONPATH=/work/research/src pytest -v"
     ```
     Pastikan `max_abs_diff_vs_lgbm <= 1e-5` pada ketiga `*.meta.json` di `models/active/`.
   - **Langkah D — Gerbang Holdout Final SATU KALI (P5 — wajib holdout baru untuk siklus riset baru):**
     > Holdout `2026-11-13 .. 2026-11-30 UTC` **sudah terpakai (`NO-GO`)**. Jangan pernah tuning setelah melihat hasil holdout.
     ```bash
     docker run --rm -v "$PWD:/work" -w /work/research scalper-ml:latest \
       python -m scalper_research.training.run_holdout_eval \
         --config-dir /work/config \
         --historical-dir /work/data/historical \
         --models-dir /work/models/active \
         --output-json /work/data/reports/p5_holdout_report.json \
         --initial-equity 10000 \
         --window-days 6 \
         --confirm-one-shot-holdout
     ```
     Arsipkan model lama ke `models/archive/<YYYYMMDD>/` sebelum mengganti `models/active/`.
     Syarat **`GO`** (`D-017`, seluruhnya wajib lulus): expectancy bersih `> $0`, Profit Factor `>= 1.2`, Max Drawdown `<= 10%`, trade OOS `>= 300`, dan `stress_2x` tetap positif (`net_pnl > 0` & `expectancy > 0`).
   - **Langkah E — Cek cepat Golden Parity Rust (opsional bila `feature_names` atau fitur berubah):**
     Pastikan `cargo test --test golden_parity` di `engine/` tetap lulus (`<= 1e-5`) sebelum menyalin model ke VPS.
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
