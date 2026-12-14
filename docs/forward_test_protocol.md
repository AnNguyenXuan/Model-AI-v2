# Giao Thức Forward Test & Điều Kiện Dừng (Kill-Switch) — `BTC H2B-V2`

Tài liệu quy định kỷ luật vận hành thực chiến cho nhánh **`btc-h2b-v2-signal-bot`** nhằm đảm bảo kết quả Forward Test phản ánh trung thực kỳ vọng định lượng và bảo vệ vốn trước rủi ro gãy cấu trúc thị trường.

---

## 1. Cấu hình Đóng Băng Khi Vận Hành Forward Test

| Hạng mục | Giá trị đóng băng (`config/config.yaml`) |
| :--- | :--- |
| Tài sản & nguồn dữ liệu | `BTCUSDT` — Binance USDT-M Futures Public API (`1H` + `4H`, 24/7 UTC) |
| Chế độ vận hành | **Signal-Only** qua Telegram (`🟣 BITCOIN [H2B-V2 QUANT]`, mã `#BTCUSDT-H2BV2-...`) |
| Trạm 1 & 2 (Động cơ lõi) | `4H EMA50/200` + `24H Net Taker USD Delta Z-Score >= 2.0` (chuẩn hóa `168H`) |
| Trạm 3 (Chống hấp thụ) | `min_close_efficiency = 0.50` |
| Trạm 4 (Chống FOMO OI) | `max_oi_24h_change_pct = 3.5` (`OI_24h < +3.5%`) |
| Trạm 5 (Kiểm soát Carry) | `max_adverse_funding_8h = 0.0003` (`<= +3 bps / 8h`) |
| Trạm 6 (Định cỡ & Thoát) | `EWMA Vol-Targeting` (`λ=0.94`, `Target=50%`, `Risk 0.25%..0.75%`), `SL = 2.5 ATR`, `MaxLev <= 2.0x`, thoát kênh `Donchian 36H` |

---

## 2. Điều Kiện Dừng Cứng (One-Way Latched Kill-Switch)

Dừng ngay container `btc-h2b-v2-signal-bot` và tiến hành kiểm toán toàn diện (không tự bật lại nếu chưa xác minh nguyên nhân) khi xảy ra **bất kỳ** ngưỡng nào sau đây:

1. **Sụt giảm từ đỉnh theo đơn vị R (Peak-to-Trough R Drawdown):**
   - $\text{Peak\_R} - \text{Current\_R} \ge 12.0\text{R}$ (lỗ lũy kế từ đỉnh **`<= -12.0R`**).
   - *Cơ sở định lượng:* Trên toàn bộ 7 năm lịch sử (`2020–2026`, `151` lệnh sau phí & funding thật), Max R Drawdown của `H2B-V2` chỉ là **`-9.20R`** (và trên Sealed Vault là `-2.44R`). Vượt `-12.0R` là dấu hiệu cấu trúc vi cấu trúc sàn đã thay đổi vượt biên lịch sử.
2. **Sụt giảm vốn từ đỉnh (Equity Drawdown thực tế):**
   - `Max Equity Drawdown >= 8.0%` (so với MaxDD lịch sử 7 năm là `5.15%`).
3. **Trượt giá thực tế vượt ngưỡng chịu đựng:**
   - Sau tối thiểu `10` sự kiện (`ENTRY` + `SIGNAL_EXIT`), trượt giá trung bình thực đo trong `logs/btc_h2b_v2_slippage_log.csv` vượt quá **`> 15 bps / chiều`** (`> 30 bps` khứ hồi).

---

## 3. Quy Tắc Không Tinh Chỉnh Giữa Chừng (Zero-Tweak Discipline)

- Không chỉnh sửa bất kỳ ngưỡng nào (`Z`, `CloseEff`, `OI_24h`, `Funding`, `EWMA Vol`) trong suốt chu kỳ đánh giá tối thiểu **6 tháng** hoặc **20–30 lệnh đã đóng**.
- Mọi thay đổi tham số bắt buộc phải chốt kỳ đánh giá cũ, gắn commit hash mới và tính lại thống kê từ lệnh số `0`.
