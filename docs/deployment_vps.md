# Hướng Dẫn Triển Khai & Vận Hành 24/7 Trên VPS Linux (Docker)

Tài liệu hướng dẫn triển khai container **`btc-h2b-v2-signal-bot`** trên VPS Linux (**Ubuntu/Debian** hoặc **Rocky Linux 9.x / RHEL**).

- **Cấu hình VPS tối thiểu:** 1 vCPU, 512 MB – 1 GB RAM, 5 GB ổ cứng trống (container tiêu thụ ~40 MB RAM).
- **Không cần Binance API Key:** Bot chạy ở chế độ **Signal-Only** (chỉ gửi tín hiệu Telegram, chạy dưới user non-root `botuser`) và đọc 3 endpoint công khai của Binance USDT-M Futures (`/fapi/v1/klines`, `/futures/data/openInterestHist`, `/fapi/v1/fundingRate`, `/fapi/v1/ticker/price`).
- **Tương thích chạy song song tuyệt đối:** Có thể deploy trên VPS mới hoặc chạy song song ngay trên cùng VPS đang chạy `gold-signal-bot`, `btc-signal-bot`, `btc-h2b-signal-bot` (khác thư mục `/opt/btc-h2b-v2-bot`, khác tên container, khác SQLite DB và khác nhãn Telegram).

---

## Bước 1 — Cài đặt Docker trên VPS Linux (nếu VPS chưa có Docker)

### 1.1 Ubuntu / Debian
```bash
sudo apt update && sudo apt install -y ca-certificates curl git
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER
```

### 1.2 Rocky Linux 9.x / RHEL
```bash
sudo dnf install -y dnf-plugins-core git curl
sudo dnf config-manager --add-repo https://download.docker.com/linux/rhel/docker-ce.repo
sudo dnf install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
sudo systemctl enable --now docker
```

> **Lưu ý tường lửa trên Rocky Linux 9.x (`nftables`):**
> Nếu chain `forward` của `nftables` đặt policy `drop`, hãy đảm bảo cho phép interface `docker0` / `br-*` đi qua `forward` và kiểm tra kết nối từ container tới Binance Futures bằng:
> `docker run --rm curlimages/curl -s https://fapi.binance.com/fapi/v1/ping`

---

## Bước 2 — Clone Repo, Cấu hình `.env` & Khởi chạy Container

```bash
# 1. Clone repo độc lập vào /opt/btc-h2b-v2-bot
git clone https://github.com/AnNguyenXuan/Model-AI-v2.git /opt/btc-h2b-v2-bot
cd /opt/btc-h2b-v2-bot

# 2. Tạo file .env chứa thông tin Telegram Bot và khóa quyền đọc
cat << 'EOF' > .env
TELEGRAM_BOT_TOKEN=123456789:ABCDEF...
TELEGRAM_CHAT_ID=-1001234567890
LOG_LEVEL=INFO
TZ=UTC
EOF
chmod 600 .env

# 3. Cấp quyền thư mục dữ liệu & nhật ký cho user botuser (UID 1000 trong container)
mkdir -p data logs
chown -R 1000:1000 data logs

# 4. Build Docker image & gửi tin nhắn kiểm tra Telegram
docker compose build
docker compose run --rm btc-h2b-v2-signal-bot python main.py --mode test-telegram --config config/config.yaml

# 5. Chạy thử đúng 1 chu kỳ Live (--once) để xác nhận luồng Klines + OI + Funding hoạt động mượt
docker compose run --rm btc-h2b-v2-signal-bot python main.py --mode live --config config/config.yaml --once

# 6. Khởi chạy chính thức 24/7 ở chế độ chạy nền
docker compose up -d
```

---

## Bước 3 — Giám sát, Cập nhật & Dừng Khẩn cấp

```bash
# 1. Kiểm tra trạng thái container (Up & healthy)
docker ps --filter "name=btc-h2b-v2-signal-bot" --format "table {{.Names}}\t{{.Status}}\t{{.RunningFor}}"

# 2. Theo dõi log realtime
docker logs -f --tail=50 btc-h2b-v2-signal-bot

# 3. Kiểm tra nhật ký đo trượt giá thật (Real Slippage Audit)
cat /opt/btc-h2b-v2-bot/logs/btc_h2b_v2_slippage_log.csv

# 4. Truy vấn 10 tín hiệu gần nhất trong SQLite DB
docker exec btc-h2b-v2-signal-bot python -c "import sqlite3; c=sqlite3.connect('data/btc_h2b_v2_signals.db'); print(c.execute('SELECT signal_id, direction, entry, risk_pct, status, realized_r FROM signals ORDER BY timestamp DESC LIMIT 10').fetchall())"

# 5. Cập nhật phiên bản mới từ GitHub
cd /opt/btc-h2b-v2-bot
git pull --ff-only origin main
docker compose up -d --build

# 6. Dừng khẩn cấp (khi chạm điều kiện Kill-Switch)
cd /opt/btc-h2b-v2-bot && docker compose stop
```
