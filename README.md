# Model-AI-v2 — BTC H2B-V2 (6-Station Quant Order-Flow & Derivatives Signal System)

Hệ thống phát hiện và gửi tín hiệu giao dịch định lượng **24/7 trên Binance USDT-M Futures** (**Signal-Only qua Telegram**), vận hành độc lập hoàn toàn trên **VPS Linux bằng Docker** (`btc-h2b-v2-signal-bot`).

**`H2B-V2`** là thế hệ nâng cấp toàn diện từ động cơ dòng tiền chủ động `H2B V1`, tích hợp thêm **Vi cấu trúc Sổ lệnh (Anti-Absorption)**, **Đòn bẩy Hợp đồng mở (Open Interest Anti-Crowding)**, **Kiểm soát Chi phí Nuôi lệnh (Funding Carry Cap)** và **Định cỡ Vị thế Thích nghi (EWMA RiskMetrics Volatility Targeting)**.

---

## 1. Kiến trúc 6 Trạm Kiểm soát của `H2B-V2`

```text
[BINANCE USDT-M FUTURES PUBLIC API — KHÔNG CẦN API KEY]
  ├─ /fapi/v1/klines (1H & 4H): OHLC, Volume, QuoteVolume (USD), TakerBuyVolume
  ├─ /futures/data/openInterestHist (1H): Tổng hợp đồng mở (Open Interest)
  └─ /fapi/v1/fundingRate (8H): Phí Funding đã chốt gần nhất
         │
         ▼ (Chỉ xử lý nến ĐÃ ĐÓNG CỬA tại HH:00:10 UTC — Chống Repaint & Look-Ahead 100%)
  1. [TRẠM 1 — XU HƯỚNG VĨ MÔ 4H]      Close_4H > EMA50_4H > EMA200_4H (BUY) | < (SELL)
  2. [TRẠM 2 — ĐỘNG CƠ ORDER-FLOW 24H] |Z-Score(24H Net Taker USD Delta / 168H)| >= 2.0
  3. [TRẠM 3 — CHỐNG HẤP THỤ LIMIT]    Close Location Efficiency >= 0.50 (Không rút râu ngược >50%)
  4. [TRẠM 4 — CHỐNG FOMO ĐÒN BẨY]     Open Interest 24H Change < +3.5% (Sổ lệnh chưa chất đống thanh lý)
  5. [TRẠM 5 — KIỂM SOÁT CARRY COST]   Funding 8H ngược chiều <= +0.03% (+3 bps / 8h)
  6. [TRẠM 6 — ĐỊNH CỠ & VÒNG ĐỜI]     EWMA Vol-Targeting (λ=0.94, Risk 0.25%..0.75%) + SL 2.5 ATR + Exit DC36H
```

---

## 2. Kết quả Kiểm chứng Định lượng 7 Năm (`2020–2026`, `60,930` nến `1H` Futures)

*(Mô phỏng thực tế: khớp lệnh tại `Open[t+1]`, ưu tiên kiểm tra SL trước trong cùng nến, trừ đủ **`10 bps` Taker + `5 bps` Slippage + Funding 8H thật của Binance Futures**)*

| Giai đoạn kiểm định | Chiến lược | Số lệnh | Win Rate | Profit Factor | Expectancy | Tổng R | Lợi suất vốn | Max Drawdown | Calmar |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **In-Sample 5 Năm**<br>(`2020-01 → 2024-12`) | `BTC CORE` | `196` | `29.1%` | `1.79` | `+0.558R` | `+109.36R` | `+66.86%` | `7.37% (-15.26R)` | `1.47` |
| | `H2B V1` | `137` | `34.3%` | `2.52` | `+0.879R` | `+120.46R` | `+77.74%` | `4.65% (-9.48R)` | `2.64` |
| | **`H2B V2 (Full 6 Trạm)`** | **`106`** | **`37.7%`** | **`3.05`** | **`+1.112R`** | **`+117.86R`** | **`+95.71%`** | **`5.15% (-9.20R)`** | **`2.81`** |
| **Out-of-Sample 1**<br>(`2025-01 → 2026-03`) | `BTC CORE` | `54` | `29.6%` | `1.11` | `+0.083R` | `+4.50R` | `+1.90%` | `3.78% (-7.68R)` | `0.40` |
| | `H2B V1` | `38` | `39.5%` | `1.64` | `+0.394R` | `+14.98R` | `+7.47%` | `3.46% (-7.02R)` | `1.72` |
| | **`H2B V2 (Tín hiệu thuần)`** | **`29`** | **`51.7%`** | **`2.11`** | **`+0.575R`** | **`+16.68R`** | **`+8.44%`** | **`1.98% (-3.99R)`** | **`3.39`** |
| **Sealed Vault Khóa Kín**<br>(`2026-04 → 2026-12`) | `BTC CORE` | `30` | `30.0%` | `1.81` | `+0.562R` | `+16.87R` | `+8.36%` | `4.14% (-8.43R)` | `2.92` |
| | `H2B V1` | `22` | `40.9%` | `3.23` | `+1.448R` | `+31.85R` | `+16.72%` | `2.24% (-4.53R)` | `10.96` |
| | **`H2B V2 (Full 6 Trạm)`** | **`16`** | **`56.2%`** | **`5.95`** | **`+2.350R`** | **`+37.61R`** | **`+24.43%`** | **`1.71% (-2.44R)`** | **`21.37`** |
| **Toàn kỳ 7 Năm**<br>(`2020-01 → 2026-12`) | `BTC CORE` | `280` | `29.3%` | `1.66` | `+0.467R` | `+130.73R` | `+84.25%` | `7.37% (-15.26R)` | `1.25` |
| | `H2B V1` | `197` | `36.0%` | `2.43` | `+0.849R` | `+167.30R` | `+122.96%` | `4.65% (-9.48R)` | `2.65` |
| | **`H2B V2 (Full 6 Trạm)`** | **`151`** | **`42.4%`** | **`3.15`** | **`+1.140R`** | **`+172.15R`** | **`+159.05%`** | **`5.15% (-9.20R)`** | **`2.86`** |

- **Thống kê chuẩn quỹ (Toàn kỳ 7 năm):** `Sortino = 7.57` · `Deflated Sharpe Ratio (DSR) = 100.0%` · `6/7` năm lãi dương R.

---

## 3. Cấu trúc Thư mục

```text
Model-AI-v2/
├── config/
│   └── config.yaml                     # Cấu hình production đóng băng của BTC H2B-V2
├── docs/
│   ├── architecture.md                 # Kiến trúc hệ thống 3 luồng dữ liệu & chống Look-Ahead
│   ├── strategy_spec.md                # Đặc tả toán học đầy đủ 6 Trạm & Báo cáo kiểm định 7 năm
│   ├── testing.md                      # Hướng dẫn Unit Tests, Truncation Test & tái lập Backtest
│   ├── deployment_vps.md               # Hướng dẫn triển khai Docker 24/7 trên VPS Linux
│   └── forward_test_protocol.md        # Giao thức Forward Test, Kill-Switch (-12R) & Slippage Audit
├── src/
│   ├── config.py                       # Đọc YAML, .env & RotatingFileHandler logging
│   ├── models.py                       # Domain models (Candle + Order-Flow + OI + Funding, TradePlan)
│   ├── data/
│   │   ├── pipeline.py                 # Làm sạch nến 24/7 UTC, drop_unclosed, resample & align MTF
│   │   └── providers/                  # BinanceProvider (Klines + OI + Funding Live) & CsvDataProvider
│   ├── features/                       # Chỉ báo nhân quả (EMA, RSI, ATR, ADX, MACD) & Registry
│   ├── strategy/
│   │   ├── base.py & factory.py        # BaseStrategy & Engine Factory
│   │   └── btc/
│   │       ├── orderflow_delta_v2.py   # [LÕI CHÍNH] BtcOrderFlowDeltaV2Strategy (6 Trạm)
│   │       ├── orderflow_delta.py      # Bản H2B V1 dùng để đối chứng kiểm định
│   │       └── turtle_breakout.py      # Bản BTC CORE (Donchian 96H) dùng để đối chứng kiểm định
│   ├── risk/trade_planner.py           # Tính SL ATR, EWMA dynamic risk_pct, trần đòn bẩy 2x, signal_exit
│   ├── backtest/                       # BacktestEngine (`next_open`, SL-first) & Metrics định lượng
│   ├── storage/state_store.py          # SQLite StateStore (`data/btc_h2b_v2_signals.db`)
│   ├── notifier/telegram.py            # TelegramNotifier (Tín hiệu, Thoát kênh 36H, Slippage, Heartbeat)
│   └── runner/                         # BacktestRunner & LiveRunner 24/7 UTC
├── scripts/
│   ├── download_h2b_v2_history.py      # Tải 7 năm dữ liệu Binance Futures (Klines + OI + Funding)
│   └── run_h2b_v2_validation.py        # Script kiểm định đối chiếu H2B-V2 vs H2B-V1 & BTC CORE
├── tests/                              # Bộ Unit & Integration Tests toàn diện
├── Dockerfile & docker-compose.yml     # Cấu hình đóng gói container `btc-h2b-v2-signal-bot`
└── main.py                             # Điểm khởi chạy CLI duy nhất
```

---

## 4. Bắt đầu nhanh (Local & VPS Docker)

### Chạy cục bộ (Local)
```bash
# 1. Cài đặt phụ thuộc tối thiểu (Python >= 3.11)
pip install -r requirements.txt

# 2. Chạy toàn bộ Unit & Integration Tests
python -m unittest discover -s tests -v

# 3. Tải dữ liệu lịch sử 7 năm từ Binance Futures (nếu chạy trên máy mới chưa có CSV)
python scripts/download_h2b_v2_history.py

# 4. Chạy Backtest & Kiểm định đối chiếu 7 năm
python main.py --mode backtest --config config/config.yaml
python scripts/run_h2b_v2_validation.py

# 5. Kiểm tra kết nối Telegram & chạy thử 1 chu kỳ Live (--once)
python main.py --mode test-telegram --config config/config.yaml
python main.py --mode live --config config/config.yaml --once
```

### Triển khai 24/7 trên VPS qua Docker
```bash
git clone https://github.com/AnNguyenXuan/Model-AI-v2.git /opt/btc-h2b-v2-bot
cd /opt/btc-h2b-v2-bot

# Tạo file .env (chỉ cần TELEGRAM_BOT_TOKEN và TELEGRAM_CHAT_ID; KHÔNG cần Binance API Key)
cat << 'EOF' > .env
TELEGRAM_BOT_TOKEN=123456789:ABCDEF...
TELEGRAM_CHAT_ID=-1001234567890
LOG_LEVEL=INFO
TZ=UTC
EOF
chmod 600 .env

mkdir -p data logs && chown -R 1000:1000 data logs
docker compose build
docker compose run --rm btc-h2b-v2-signal-bot python main.py --mode test-telegram --config config/config.yaml
docker compose up -d
```

Xem chi tiết hướng dẫn vận hành, xử lý tường lửa và giám sát container tại [docs/deployment_vps.md](docs/deployment_vps.md).
