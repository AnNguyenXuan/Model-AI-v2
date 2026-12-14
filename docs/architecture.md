# Kiến Trúc Hệ Thống — BTC H2B-V2 (6-Station Quant Order-Flow)

Tài liệu mô tả kiến trúc phần mềm, cơ chế đồng bộ 3 luồng dữ liệu phái sinh trực tiếp từ **Binance USDT-M Futures** và các chốt chặn kỹ thuật chống **Look-Ahead Bias** & **Repaint** khi vận hành 24/7.

---

## 1. Sơ đồ Luồng Dữ liệu Tổng thể

```mermaid
flowchart TD
    subgraph Binance["Binance USDT-M Futures Public REST (No API Key)"]
        K["/fapi/v1/klines<br/>(1H, 4H, 1D OHLC + QuoteVol + TakerBuy)"]
        OI["/futures/data/openInterestHist<br/>(1H Open Interest)"]
        FR["/fapi/v1/fundingRate<br/>(8H Settled Funding Rate)"]
        TK["/fapi/v1/ticker/price<br/>(Instant Live Price)"]
    end

    K --> BP["BinanceProvider<br/>(Causal bisect_right <= candle_close_ts)"]
    OI --> BP
    FR --> BP

    BP --> PL["Data Pipeline<br/>(clean_candles -> drop_unclosed_candles -> align_higher_timeframe)"]
    PL --> FE["Causal Indicators<br/>(1H ATR14 · 4H EMA50/200)"]
    FE --> ST["BtcOrderFlowDeltaV2Strategy<br/>(6-Station Sequential Filter + EWMA Vol-Targeting)"]
    ST --> TP["TradePlanner<br/>(SL = 2.5 ATR · MaxLev <= 2.0x · Donchian 36H Exit)"]
    TP --> DB[("SQLite StateStore<br/>data/btc_h2b_v2_signals.db")]
    TK --> SL["Real Slippage Audit<br/>logs/btc_h2b_v2_slippage_log.csv"]
    TP --> SL
    DB --> TG["TelegramNotifier<br/>(Signal · Exit · Heartbeat · Error Alert)"]
```

---

## 2. Trách nhiệm từng Tầng Module

| Module | File chính | Trách nhiệm kỹ thuật |
| :--- | :--- | :--- |
| **Data Ingestion** | `src/data/providers/binance.py`, `csv_provider.py` | Thu thập 3 luồng phái sinh công khai của Binance Futures ở chế độ Live (hoặc đọc file CSV 17 cột ở chế độ Backtest). Ghép `open_interest` và `funding_rate` theo nguyên tắc nhân quả nghiêm ngặt (`snapshot_ts <= candle_open_ts + 3600`). |
| **Time-Series Pipeline** | `src/data/pipeline.py` | Khử trùng, loại bỏ nến lỗi giá, cắt bỏ nến chưa đóng (`drop_unclosed_candles`), kiểm tra đứt gãy chuỗi 24/7 (`validate_no_gaps`) và đồng bộ đa khung `1H -> 4H / 1D` không rò rỉ tương lai (`align_higher_timeframe`). |
| **Feature Engine** | `src/features/indicators.py`, `registry.py` | Tính chỉ báo kỹ thuật thuần nhân quả (`EMA`, `ATR` chuẩn Wilder, `RSI`, `ADX`, `MACD`), trả `None` trong giai đoạn warm-up. |
| **6-Station Strategy** | `src/strategy/btc/orderflow_delta_v2.py` | Thực thi tuần tự 6 trạm kiểm soát: `4H EMA Regime` $\to$ `24H Net Taker USD Delta Z-Score` $\to$ `Close Efficiency >= 0.50` $\to$ `OI_24h < +3.5%` $\to$ `Funding_8h <= +3 bps` $\to$ `EWMA (λ=0.94) Volatility Targeting`, cùng hàm thoát lệnh chủ động `should_exit` (`Donchian 36H`). |
| **Risk & Lifecycle** | `src/risk/trade_planner.py` | Nhận `risk_pct_override` động từ Trạm 6 (`0.25%..0.75%`), tính khoảng cách `SL = 2.5 × ATR(14)_1H`, khóa trần đòn bẩy vật lý `max_leverage <= 2.0x`, kiểm tra `SL_HIT` ưu tiên trước (worst-case). |
| **Persistence & Ops** | `src/storage/state_store.py`, `src/runner/live_runner.py`, `src/notifier/telegram.py` | Lưu trạng thái SQLite bền vững qua mọi lần khởi động lại container; đánh thức đúng `HH:00:10 UTC`; chống gửi trùng tuyệt đối theo `signal_id`; ghi nhật ký trượt giá thật và gửi báo cáo sức khỏe `Heartbeat` hàng ngày. |

---

## 3. Ba Chốt chặn Chống Sai lệch Thực chiến

1. **Zero-Lookahead & Anti-Repaint:**
   - `LiveRunner` thức dậy lúc `HH:00:10 UTC` (10 giây sau khi cây nến `1H` trước đó đã đóng hoàn toàn trên máy chủ Binance) và lập tức chạy `drop_unclosed_candles(..., now_ts=ref_ts)`.
   - Tại cây nến `1H` mở lúc `09:00` (đóng lúc `10:00`), `align_higher_timeframe` chỉ ghép cây nến `4H` gần nhất đã đóng lúc `08:00` (`04:00 -> 08:00`), tuyệt đối không đọc cây nến `4H` `08:00 -> 12:00` đang chạy dở.
2. **Dùng chung 100% Lõi Chiến lược cho Backtest & Live:**
   - Cùng một class `BtcOrderFlowDeltaV2Strategy` và `TradePlanner` vận hành trong cả `BacktestEngine` lẫn `LiveRunner`, đảm bảo không có độ vênh logic giữa nghiên cứu và vận hành.
3. **Cô lập Tài nguyên Tuyệt đối khi Deploy Đa Bot:**
   - Container mang tên riêng `btc-h2b-v2-signal-bot`, dùng SQLite riêng `data/btc_h2b_v2_signals.db`, log riêng `logs/btc_h2b_v2_bot.log` và nhãn Telegram riêng `🟣 BITCOIN [H2B-V2 QUANT]` (`#BTCUSDT-H2BV2-YYYYMMDD-HHMM`), cho phép chạy độc lập hoặc chạy song song trên cùng VPS với các thế hệ bot trước mà không gây bất kỳ xung đột nào.
