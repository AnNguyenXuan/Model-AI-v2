# Đặc Tả Toán Học & Báo Cáo Kiểm Chứng — Chiến Lược `BTC H2B-V2`

Tài liệu đặc tả đầy đủ mô hình toán học của dây chuyền **6 Trạm Kiểm soát (`6-Station Quant Order-Flow & Derivatives Microstructure`)** và kết quả kiểm chứng định lượng trên 7 năm dữ liệu thực tế của **Binance USDT-M Futures (`2020–2026`)**.

---

## 1. Triết lý Cốt lõi

Trên thị trường Hợp đồng Tương lai Vĩnh cửu (`Perpetual Futures`), dòng tiền mua/bán chủ động bằng lệnh Market (`Net Taker USD Delta`) là tín hiệu dẫn dắt mạnh mẽ giúp vào lệnh sớm ngay từ nền tích lũy trước khi giá phá kênh xa. Tuy nhiên, nếu chỉ dùng tín hiệu Order-Flow thuần thì vẫn chịu hai loại bẫy vi cấu trúc điển hình:
1. **Bẫy Hấp thụ Sổ lệnh (Order-Book Absorption Trap):** Khối lượng lệnh Market Buy/Sell nổ rất lớn (`|Z| >= 2.0`), nhưng đâm thẳng vào bức tường lệnh `Limit` khổng lồ của tạo lập thị trường khiến giá bị dội ngược tạo râu nến dài.
2. **Bẫy Cao trào Đòn bẩy Muộn (Crowded Leverage Climax):** Dòng tiền Taker nổ *sau khi* lượng Hợp đồng mở (`Open Interest`) đã tăng nóng suốt 24 giờ trước đó (hoặc Funding Rate đã nghiêng cực đoan) — báo hiệu đám đông đòn bẩy vào muộn, tạo bể thanh lý dày đặc ngay sau lưng giá và dễ bị quét Stop Loss.

**`H2B-V2`** giải quyết triệt để hai điểm mù trên đồng thời bổ sung bộ điều tiết quy mô vốn theo độ biến động điều kiện **EWMA RiskMetrics**.

---

## 2. Đặc tả Toán học 6 Trạm Kiểm soát (Đánh giá tại đóng nến `1H` thứ $t$)

### Trạm 1 — Chế độ Xu hướng Vĩ mô (`4H Dual-EMA Regime`)
Gọi $c^{(4\text{h})}_{\tau(t)}$ là cây nến `4H` gần nhất **đã đóng hoàn toàn** tại thời điểm đóng nến `1H` thứ $t$:
- Chỉ cho phép chiều **`BUY`** khi: $\text{Close}^{(4\text{h})}_{\tau(t)} > \text{EMA}_{50,\tau(t)}^{(4\text{h})} > \text{EMA}_{200,\tau(t)}^{(4\text{h})}$.
- Chỉ cho phép chiều **`SELL`** khi: $\text{Close}^{(4\text{h})}_{\tau(t)} < \text{EMA}_{50,\tau(t)}^{(4\text{h})} < \text{EMA}_{200,\tau(t)}^{(4\text{h})}$.
- Các trạng thái giao thoa còn lại $\implies$ Đứng ngoài.

### Trạm 2 — Động cơ Lõi: Đột biến Dòng tiền Chủ động (`24H Net Taker USD Delta Z-Score`)
1. **Dòng tiền chủ động ròng bằng USD trên từng nến `1H` thứ $k$** (dùng trực tiếp trường `taker_buy_quote_volume` từ Binance Klines API):
   $$\text{DeltaUSD}_k = 2 \cdot \text{TakerBuyQuoteVol}_k - \text{QuoteVol}_k$$
   *(Fallback nếu nguồn dữ liệu không có `taker_buy_quote_volume`: $\text{QuoteVol}_k \times (2 \cdot \text{TakerBuyVol}_k / \text{Vol}_k - 1)$.)*
2. **Tích lũy trên cửa sổ 24 giờ (`delta_window_bars = 24`):**
   $$S_t = \sum_{k=t-23}^{t} \text{DeltaUSD}_k$$
3. **Chuẩn hóa Z-Score so với đúng 168 giờ (7 ngày) liền trước (`zscore_window_bars = 168`):**
   $$Z_t = \frac{S_t - \mu(S_{t-168 \dots t-1})}{\sigma(S_{t-168 \dots t-1})}$$
- Kích hoạt ứng viên **`BUY`** khi $Z_t \ge +2.00$; ứng viên **`SELL`** khi $Z_t \le -2.00$.

### Trạm 3 — Bộ lọc Chống Hấp thụ Sổ lệnh (`Close Location Efficiency >= 0.50`)
Với biên độ cây nến $\text{Range}_t = \text{High}_t - \text{Low}_t > 0$:
$$\text{Eff}_t = \begin{cases} \dfrac{\text{Close}_t - \text{Low}_t}{\text{High}_t - \text{Low}_t} & \text{nếu } \text{BUY} \\[10pt] \dfrac{\text{High}_t - \text{Close}_t}{\text{High}_t - \text{Low}_t} & \text{nếu } \text{SELL} \end{cases}$$
- **Điều kiện qua trạm:** $\text{Eff}_t \ge 0.50$ (phe Taker chủ động phải giữ được giá đóng cửa ở nửa thuận lợi của cây nến, không bị tường Limit đẩy lùi quá 50%).

### Trạm 4 — Bộ lọc Chống Cao trào Đòn bẩy (`Open Interest 24H < +3.5%`)
Gọi $\text{OI}_t$ là tổng hợp đồng mở đã công bố tính đến thời điểm đóng nến $t$ và $\text{OI}_{t-24}$ là giá trị tương ứng 24 giờ trước:
$$\Delta \text{OI}_{24\text{h}, t} = \left(\frac{\text{OI}_t}{\text{OI}_{t-24}} - 1\right) \times 100\%$$
- **Điều kiện qua trạm:** $\Delta \text{OI}_{24\text{h}, t} < +3.5\%$.

### Trạm 5 — Bộ lọc Chi phí Nuôi lệnh (`Adverse 8H Funding Carry <= +3 bps`)
Gọi $f_t$ là mức phí Funding 8H đã chốt gần nhất tính đến thời điểm đóng nến $t$:
- Chặn **`BUY`** nếu $f_t > +0.0003$ (`+3 bps / 8h` $\approx +32.8\%/\text{năm}$).
- Chặn **`SELL`** nếu $f_t < -0.0003$ (`-3 bps / 8h`).

### Trạm 6 — Định cỡ Vị thế Thích nghi `EWMA Vol-Targeting` & Quản trị Thoát lệnh
1. **Dự báo biến động điều kiện năm hóa bằng EWMA RiskMetrics ($\lambda = 0.94$):**
   $$\hat{\sigma}_k^2 = 0.94\,\hat{\sigma}_{k-1}^2 + 0.06\,\left[\ln\!\left(\frac{\text{Close}_k}{\text{Close}_{k-1}}\right)\right]^2, \qquad \hat{\sigma}_{\text{ann}, t} = \sqrt{\hat{\sigma}_t^2 \times 365 \times 24}$$
2. **Định cỡ phần trăm rủi ro cho lệnh (`vol_target_ann = 0.50`, `base_risk_pct = 0.50%`):**
   $$\text{Risk\%}_t = \text{clip}\!\left(0.50\% \times \frac{0.50}{\hat{\sigma}_{\text{ann}, t}},\ 0.25\%,\ 0.75\%\right)$$
3. **Cắt lỗ cứng & Trần đòn bẩy vật lý:**
   - Khoảng dừng lỗ: $\text{SL\_Dist} = 2.5 \times \text{ATR}_{14,t}^{(1\text{h})}$ (từ chối kèo nếu $\text{SL\_Dist} / \text{Entry} < 0.25\%$).
   - Giới hạn đòn bẩy thực tế tối đa `max_leverage = 2.0x`.
4. **Thoát lệnh chủ động theo xu hướng (`Donchian 36H Trailing Exit`):**
   - Không đặt chốt lời cố định để không cắt cụt đuôi phải (*right-tail payoff*).
   - Đóng lệnh chủ động (`SIGNAL_EXIT`) tại `Open` nến kế tiếp khi:
     - Đang `BUY`: $\text{Close}_t < \min(\text{Low}_{t-36 \dots t-1})$.
     - Đang `SELL`: $\text{Close}_t > \max(\text{High}_{t-36 \dots t-1})$.
   - Giữ tối đa `1440` nến `1H` (60 ngày); `cooldown = 1` nến sau khi đóng.

---

## 3. Báo cáo Kiểm chứng Định lượng Đa Chu kỳ (`2020–2026`)

*(Khớp `Open[t+1]`, kiểm tra SL trước, chi phí thực tế: **`10 bps` Taker + `5 bps` Slippage + Funding 8H thật**)*

### 3.1 Tổng hợp 5 Giai đoạn Kiểm định (`scripts/run_h2b_v2_validation.py`)

| Giai đoạn kiểm định | Cấu hình `H2B-V2` | Số lệnh | Win Rate | Profit Factor | Expectancy | Tổng R | Lợi suất vốn | Max DD | Calmar |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **In-Sample 5 Năm** (`2020-01 → 2024-12`) | `Tín hiệu thuần (Trạm 1..5)` | `106` | `37.7%` | `3.05` | `+1.112R` | `+117.86R` | `+75.77%` | `4.51% (-9.20R)` | `2.67` |
| | **`Full 6 Trạm (+EWMA VolTarget)`** | **`106`** | **`37.7%`** | **`3.05`** | **`+1.112R`** | **`+117.86R`** | **`+95.71%`** | **`5.15% (-9.20R)`** | **`2.81`** |
| **Out-of-Sample 1** (`2025-01 → 2026-03`) | `Tín hiệu thuần (Trạm 1..5)` | `29` | `51.7%` | `2.11` | `+0.575R` | `+16.68R` | `+8.44%` | `1.98% (-3.99R)` | `3.39` |
| | **`Full 6 Trạm (+EWMA VolTarget)`** | **`29`** | **`51.7%`** | **`2.11`** | **`+0.575R`** | **`+16.68R`** | **`+6.38%`** | **`2.41% (-3.99R)`** | **`2.11`** |
| **Sealed Vault** (`2026-04 → 2026-12`) | `Tín hiệu thuần (Trạm 1..5)` | `16` | `56.2%` | `5.95` | `+2.350R` | `+37.61R` | `+20.14%` | `1.22% (-2.44R)` | `24.53` |
| | **`Full 6 Trạm (+EWMA VolTarget)`** | **`16`** | **`56.2%`** | **`5.95`** | **`+2.350R`** | **`+37.61R`** | **`+24.43%`** | **`1.71% (-2.44R)`** | **`21.37`** |
| **Kỷ nguyên đủ OI 5 Năm** (`2021-12 → 2026-12`) | `Tín hiệu thuần (Trạm 1..5)` | `111` | `40.5%` | `2.97` | `+1.078R` | `+119.69R` | `+77.63%` | `4.51% (-9.20R)` | `2.68` |
| | **`Full 6 Trạm (+EWMA VolTarget)`** | **`111`** | **`40.5%`** | **`2.97`** | **`+1.078R`** | **`+119.69R`** | **`+98.13%`** | **`5.15% (-9.20R)`** | **`2.82`** |
| **Toàn kỳ 7 Năm** (`2020-01 → 2026-12`) | `Tín hiệu thuần (Trạm 1..5)` | `151` | `42.4%` | `3.15` | `+1.140R` | `+172.15R` | `+129.01%` | `4.51% (-9.20R)` | `2.83` |
| | **`Full 6 Trạm (+EWMA VolTarget)`** | **`151`** | **`42.4%`** | **`3.15`** | **`+1.140R`** | **`+172.15R`** | **`+159.05%`** | **`5.15% (-9.20R)`** | **`2.86`** |

> *Lưu ý dữ liệu:* Binance Data Vision chỉ cung cấp chuỗi lịch sử `Open Interest` từ `2021-12-01`, vì vậy trong giai đoạn `2020-01 → 2021-11` Trạm 4 tự động bỏ qua; giai đoạn `2021-12 → 2026-12` phản ánh đầy đủ cả 6 trạm.

### 3.2 Phân rã Hiệu suất Từng Năm (`2020` → `2026`)

| Năm | Số lệnh `V2` | Win Rate | Profit Factor | Tổng R ròng | Lợi suất `V2 (0.5%)` | Lợi suất `V2 (Full 6 Trạm)` | Max DD `V2 Full` |
| :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **2020** | `19` | `47.4%` | `5.39` | `+46.32R` | `+25.09%` | `+27.72%` | `2.67%` |
| **2021** | `23` | `52.2%` | `1.93` | `+8.34R` | `+4.19%` | `+3.25%` | `1.02%` |
| **2022** | `20` | `30.0%` | `0.51` | `-5.59R` | `-2.78%` | `-2.37%` | `2.80%` |
| **2023** | `23` | `21.7%` | `3.53` | `+39.49R` | `+20.33%` | `+28.07%` | `5.15%` |
| **2024** | `21` | `38.1%` | `3.65` | `+29.31R` | `+15.29%` | `+18.69%` | `1.28%` |
| **2025** | `25` | `52.0%` | `1.70` | `+8.98R` | `+4.47%` | `+3.83%` | `2.26%` |
| **2026** | `20` | `55.0%` | `5.64` | `+45.31R` | `+24.71%` | `+27.49%` | `1.71%` |
