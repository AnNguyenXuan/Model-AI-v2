# Tài Liệu Kiểm Thử & Đảm Bảo Chất Lượng — `Model-AI-v2`

Hệ thống được bảo vệ bởi bộ Unit & Integration Tests tự động kiểm chứng từ tầng xử lý chuỗi thời gian, chỉ báo nhân quả, từng trạm trong 6 trạm của `H2B-V2`, luồng nạp `Open Interest` + `Funding Rate` trực tiếp của `BinanceProvider`, cho tới vòng lặp `LiveRunner` và `StateStore` SQLite.

---

## 1. Chạy Toàn bộ Bộ Kiểm thử Tự động

```bash
python -m unittest discover -s tests -v
```

### Danh mục các Nhóm Kiểm thử Chính

1. **`tests/test_pipeline_and_indicators.py` — Chuỗi thời gian & Chỉ báo nhân quả:**
   - Khử trùng, loại bỏ nến lỗi giá, giữ nguyên thứ tự thời gian (`clean_candles`).
   - Cắt bỏ nến đang chạy chưa đóng cửa (`drop_unclosed_candles`) chống repaint.
   - Tổng hợp nến `resample_candles` bảo toàn cả tổng `quote_volume` / `taker_buy_volume` lẫn trạng thái `open_interest` / `funding_rate` cuối kỳ.
   - Đồng bộ đa khung `align_higher_timeframe` đảm bảo tuyệt đối `htf_close_time <= base_close_time` (không rò rỉ nến `4H` tương lai).
   - Độ chính xác toán học của `EMA`, `ATR`, `RSI`, `ADX`, `MACD`.

2. **`tests/test_h2b_v2_strategy.py` — Kiểm chứng 6 Trạm Chiến lược & Tính Nhân quả:**
   - Khởi tạo Engine từ `config/config.yaml` qua `build_engines`.
   - Kịch bản vượt qua trọn vẹn 6 trạm và kiểm chứng `EWMA Vol-Targeting` truyền `risk_pct_override` chính xác sang `TradePlanner` (tôn trọng biên `[0.25%, 0.75%]` và trần `max_leverage <= 2.0x`).
   - Kiểm chứng độc lập từng chốt chặn:
     - **Trạm 3** chặn nến rút râu hấp thụ (`Close Efficiency < 0.50`).
     - **Trạm 4** chặn cú nổ FOMO đòn bẩy muộn (`OI_24h >= +3.5%`).
     - **Trạm 5** chặn phí nuôi lệnh quá nóng (`Adverse Funding 8H > +3 bps`).
   - **Zero-Lookahead Truncation Invariance Test:** Ghép thêm một cây nến sập giá/biến động cực đoan ở `T+1` và chứng minh quyết định, lý do vào lệnh và mức `risk_pct` tại thời điểm `T` bất biến `100%`.

3. **`tests/test_binance_live_and_store.py` — Kiểm thử Tích hợp Live API, SQLite & Telegram:**
   - Giả lập (mock) cả 3 endpoint của Binance Futures (`/fapi/v1/klines`, `/futures/data/openInterestHist`, `/fapi/v1/fundingRate`) để xác minh `BinanceProvider` ghép đúng mốc `open_interest` và `funding_rate` đã chốt `<= candle_close_ts` (tuyệt đối không ghép bản ghi của giờ kế tiếp).
   - Kiểm chứng tính chịu lỗi (fault-tolerance): nếu API phụ `openInterestHist` bị timeout tạm thời, luồng nến `klines` vẫn hoạt động an toàn không làm sập tiến trình Live.
   - Kiểm chứng tính lũy đẳng (idempotency) của `LiveRunner.run_once()` và `StateStore` SQLite (chạy lặp trên cùng một cây nến không bao giờ sinh tín hiệu trùng) cùng định dạng HTML an toàn của `TelegramNotifier`.

---

## 2. Tái lập Báo cáo Backtest & Kiểm định Định lượng 7 Năm

```bash
# 1. Tải (hoặc làm mới) dữ liệu lịch sử 7 năm từ Binance Futures
python scripts/download_h2b_v2_history.py

# 2. Chạy Backtest chuẩn qua CLI chính (xuất danh sách lệnh ra logs/backtest_trades_btc_h2b_v2.csv)
python main.py --mode backtest --config config/config.yaml

# 3. Chạy báo cáo đối chiếu đầy đủ H2B-V2 vs H2B-V1 & BTC CORE (5 giai đoạn + Funding 8H thật)
python scripts/run_h2b_v2_validation.py
```
