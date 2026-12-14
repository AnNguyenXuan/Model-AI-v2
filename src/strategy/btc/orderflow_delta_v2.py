"""
Chiến lược H2B V2 — 6-Station Order-Flow & Derivatives Microstructure Engine (1H + 4H):
Tách biệt độc lập 100% khỏi `BtcOrderFlowDeltaStrategy` (V1 đang đóng băng forward-test).

Dây chuyền 6 trạm kiểm soát tuần tự (100% nhân quả — zero-lookahead):
- Trạm 1 (Xu hướng vĩ mô 4H):
    BUY  khi Close_4H > EMA50_4H > EMA200_4H (chỉ dùng nến 4H đã đóng).
    SELL khi Close_4H < EMA50_4H < EMA200_4H.
- Trạm 2 (Động cơ lõi Order-Flow 24H Z-Score):
    Net Taker USD Delta cộng dồn `delta_window_bars` (24H), chuẩn hóa Z-score trên
    `zscore_window_bars` (168H = 7 ngày) liền trước; kích hoạt khi |Z| >= `zscore_threshold` (2.0).
- Trạm 3 (Chống bẫy hấp thụ tường Limit — Close Location Efficiency):
    Đòi hỏi nến 1H đóng cửa giữ vững trận địa >= `min_close_efficiency` (0.50):
    (Close - Low)/(High - Low) >= 0.50 với BUY; (High - Close)/(High - Low) >= 0.50 với SELL.
- Trạm 4 (Chống cao trào FOMO đòn bẩy muộn — Open Interest 24H Anti-Crowding):
    Khi có dữ liệu `open_interest > 0`, chặn vào lệnh nếu OI đã phình to >= `max_oi_24h_change_pct`
    (mặc định +3.5%) so với 24 giờ trước đó.
- Trạm 5 (Kiểm soát chi phí nuôi lệnh — Funding Carry Cap):
    Chặn BUY khi `funding_rate > max_adverse_funding_8h` (+0.0003 = +3 bps/8h);
    chặn SELL khi `funding_rate < -max_adverse_funding_8h` (-0.0003).
- Trạm 6 (Định cỡ vị thế thích nghi — EWMA RiskMetrics Volatility Targeting + Donchian 36H Exit):
    Dự báo biến động năm hóa từ chuỗi nến 1H đã đóng bằng EWMA (lambda = 0.94) và co giãn
    rủi ro lệnh nhân quả trong khoảng `[min_risk_pct, max_risk_pct]` quanh `base_risk_pct` (0.50%).
"""

from __future__ import annotations

import math
from typing import Any, Dict, Optional

from src.models import Direction, MarketContext, SignalCandidate, TradePlan
from src.strategy.base import BaseStrategy


class BtcOrderFlowDeltaV2Strategy(BaseStrategy):
    def __init__(
        self,
        cfg: Dict[str, Any],
        name: str = "btc_h2b_v2_orderflow",
        label: str = "BTC H2B V2 QUANT",
        tag: str = "H2BV2",
    ):
        self.name = name
        self.label = label
        self.tag = tag

        # Trạm 1 & 2 (Kế thừa lõi V1)
        self.delta_window_bars: int = int(cfg.get("delta_window_bars", 24))
        self.zscore_window_bars: int = int(cfg.get("zscore_window_bars", 168))
        self.zscore_threshold: float = float(cfg.get("zscore_threshold", 2.0))
        self.exit_lookback: int = int(cfg.get("exit_lookback", 36))
        self.require_4h_trend: bool = bool(cfg.get("require_4h_trend", True))
        self.allow_long: bool = bool(cfg.get("allow_long", True))
        self.allow_short: bool = bool(cfg.get("allow_short", True))
        self.min_atr_pct: float = float(cfg.get("min_atr_pct", 0.001))

        # Trạm 3 — Anti-Absorption Close Efficiency
        self.min_close_efficiency: float = float(cfg.get("min_close_efficiency", 0.50))

        # Trạm 4 — Open Interest 24H Anti-Crowding
        self.oi_lookback_bars: int = int(cfg.get("oi_lookback_bars", 24))
        raw_max_oi = cfg.get("max_oi_24h_change_pct", 3.5)
        self.max_oi_24h_change_pct: Optional[float] = float(raw_max_oi) if raw_max_oi is not None else None

        # Trạm 5 — Funding Carry Cap
        raw_max_fund = cfg.get("max_adverse_funding_8h", 0.0003)
        self.max_adverse_funding_8h: Optional[float] = float(raw_max_fund) if raw_max_fund is not None else None

        # Trạm 6 — EWMA Volatility Targeting (lambda = 0.94)
        self.enable_vol_targeting: bool = bool(cfg.get("enable_vol_targeting", True))
        self.ewma_lambda: float = float(cfg.get("ewma_lambda", 0.94))
        self.vol_target_ann: float = float(cfg.get("vol_target_ann", 0.50))
        self.base_risk_pct: float = float(cfg.get("base_risk_pct", 0.50))
        self.min_risk_pct: float = float(cfg.get("min_risk_pct", 0.25))
        self.max_risk_pct: float = float(cfg.get("max_risk_pct", 0.75))

        self._last_eval_ts: int = -1

    def get_last_eval_ts(self) -> int:
        return self._last_eval_ts

    def set_last_eval_ts(self, ts: int) -> None:
        self._last_eval_ts = ts

    def compute_current_zscore(self, ctx: MarketContext) -> Optional[float]:
        """Tính Z-score nhân quả của Net Taker USD Delta 24H so với 168H liền trước."""
        bars = ctx.recent_1h_candles
        needed = self.delta_window_bars + self.zscore_window_bars
        if len(bars) < needed:
            return None

        window = bars[-needed:]
        signed_q = []
        for b in window:
            if b.volume <= 0 or b.quote_volume <= 0:
                signed_q.append(0.0)
            else:
                ratio = b.taker_buy_volume / b.volume
                signed_q.append(b.quote_volume * (2.0 * ratio - 1.0))

        ps = [0.0] * (len(signed_q) + 1)
        for idx, val in enumerate(signed_q):
            ps[idx + 1] = ps[idx] + val

        dw = self.delta_window_bars
        rolls = [ps[k + 1] - ps[k + 1 - dw] for k in range(dw - 1, len(signed_q))]
        if len(rolls) < self.zscore_window_bars + 1:
            return None

        prior = rolls[-(self.zscore_window_bars + 1) : -1]
        cur_val = rolls[-1]
        mean = sum(prior) / len(prior)
        var = sum((x - mean) ** 2 for x in prior) / len(prior)
        if var <= 0.0:
            return None
        return (cur_val - mean) / math.sqrt(var)

    def compute_ewma_annualized_vol(self, ctx: MarketContext) -> Optional[float]:
        """Tính độ biến động điều kiện năm hóa (365*24 giờ/năm) bằng EWMA RiskMetrics trên cửa sổ nến 1H."""
        bars = ctx.recent_1h_candles
        if len(bars) < 25:
            return None
        lam = self.ewma_lambda
        r0 = math.log(bars[1].close / bars[0].close) if (bars[1].close > 0 and bars[0].close > 0) else 0.0
        var_t = r0 * r0 if r0 != 0.0 else 1e-6
        for k in range(1, len(bars)):
            c_prev = bars[k - 1].close
            c_cur = bars[k].close
            if c_prev > 0 and c_cur > 0:
                r = math.log(c_cur / c_prev)
                var_t = lam * var_t + (1.0 - lam) * (r * r)
        return math.sqrt(max(var_t, 1e-12) * 365.0 * 24.0)

    def evaluate(self, ctx: MarketContext) -> Optional[SignalCandidate]:
        c_now = ctx.candle_1h
        if c_now.timestamp <= self._last_eval_ts:
            return None
        self._last_eval_ts = c_now.timestamp

        atr_val = ctx.features_1h.get("atr_14")
        if atr_val is None or atr_val <= 0 or c_now.close <= 0:
            return None
        if (atr_val / c_now.close) < self.min_atr_pct:
            return None

        # --- TRẠM 1: ĐỊNH HƯỚNG XU HƯỚNG VĨ MÔ 4H ---
        up_allowed = self.allow_long
        dn_allowed = self.allow_short
        trend_note = "2-way Unfiltered (1H)"

        if self.require_4h_trend:
            c4 = ctx.candle_4h
            f4 = ctx.features_4h
            ema50_4h = f4.get("ema_50")
            ema200_4h = f4.get("ema_200")
            if c4 is None or ema50_4h is None or ema200_4h is None:
                return None
            up_allowed = up_allowed and (c4.close > ema50_4h and ema50_4h > ema200_4h)
            dn_allowed = dn_allowed and (c4.close < ema50_4h and ema50_4h < ema200_4h)
            if c4.close > ema50_4h > ema200_4h:
                trend_note = f"4H Tăng (Close {c4.close:,.1f} > EMA50 {ema50_4h:,.1f} > EMA200 {ema200_4h:,.1f})"
            elif c4.close < ema50_4h < ema200_4h:
                trend_note = f"4H Giảm (Close {c4.close:,.1f} < EMA50 {ema50_4h:,.1f} < EMA200 {ema200_4h:,.1f})"
            else:
                return None

        # --- TRẠM 2: ĐỘNG CƠ LÕI 24H NET TAKER USD DELTA Z-SCORE ---
        z_val = self.compute_current_zscore(ctx)
        if z_val is None:
            return None

        direction: Optional[Direction] = None
        if up_allowed and z_val >= self.zscore_threshold:
            direction = Direction.BUY
        elif dn_allowed and z_val <= -self.zscore_threshold:
            direction = Direction.SELL
        if direction is None:
            return None

        # --- TRẠM 3: CHỐNG BẪY HẤP THỤ SỔ LỆNH (CLOSE EFFICIENCY) ---
        close_eff = 1.0
        if c_now.range > 0:
            if direction == Direction.BUY:
                close_eff = (c_now.close - c_now.low) / c_now.range
            else:
                close_eff = (c_now.high - c_now.close) / c_now.range
            if close_eff < self.min_close_efficiency:
                return None

        # --- TRẠM 4: CHỐNG FOMO ĐÒN BẨY MUỘN (OPEN INTEREST 24H ANTI-CROWDING) ---
        oi_note = "OI:N/A"
        if self.max_oi_24h_change_pct is not None and len(ctx.recent_1h_candles) > self.oi_lookback_bars:
            cur_oi = c_now.open_interest
            prev_oi = ctx.recent_1h_candles[-(self.oi_lookback_bars + 1)].open_interest
            if cur_oi > 0 and prev_oi > 0:
                oi_chg_pct = (cur_oi / prev_oi - 1.0) * 100.0
                if oi_chg_pct >= self.max_oi_24h_change_pct:
                    return None
                oi_note = f"OI24h={oi_chg_pct:+.2f}%"

        # --- TRẠM 5: KIỂM SOÁT CHI PHÍ NUÔI LỆNH (FUNDING CARRY CAP) ---
        if self.max_adverse_funding_8h is not None:
            adverse_fund = c_now.funding_rate if direction == Direction.BUY else -c_now.funding_rate
            if adverse_fund > self.max_adverse_funding_8h:
                return None

        # --- TRẠM 6: ĐỊNH CỠ VỊ THẾ THÍCH NGHI (EWMA VOLATILITY TARGETING) ---
        risk_override: Optional[float] = None
        vol_note = ""
        if self.enable_vol_targeting:
            ann_vol = self.compute_ewma_annualized_vol(ctx)
            if ann_vol is not None and ann_vol > 0:
                scaled = self.base_risk_pct * (self.vol_target_ann / ann_vol)
                risk_override = round(min(max(scaled, self.min_risk_pct), self.max_risk_pct), 4)
                vol_note = f", EWMAVol={ann_vol*100:.0f}%->Risk={risk_override:.2f}%"

        setup_reason = (
            f"H2B V2 {direction.value}: Z={z_val:+.2f}, Eff={close_eff:.2f}, "
            f"{oi_note}, Fund8h={c_now.funding_rate*10000:+.1f}bps{vol_note}"
        )

        return SignalCandidate(
            symbol=ctx.symbol,
            direction=direction,
            timestamp=c_now.timestamp,
            entry_price=c_now.close,
            atr_1h=atr_val,
            confidence=0.85,
            trend_summary=trend_note,
            setup_reason=setup_reason,
            strategy_name=self.name,
            strategy_label=self.label,
            signal_tag=self.tag,
            risk_pct_override=risk_override,
        )

    def should_exit(self, ctx: MarketContext, trade: TradePlan) -> Optional[str]:
        c_now = ctx.candle_1h
        if c_now.timestamp <= trade.timestamp:
            return None
        if len(ctx.recent_1h_candles) < self.exit_lookback + 1:
            return None

        prev_bars = ctx.recent_1h_candles[-(self.exit_lookback + 1) : -1]
        if trade.direction == Direction.BUY:
            exit_low = min(b.low for b in prev_bars)
            if c_now.close < exit_low:
                return f"Close 1H ({c_now.close:,.2f}) phá đáy Donchian {self.exit_lookback}H ({exit_low:,.2f})"
        else:
            exit_high = max(b.high for b in prev_bars)
            if c_now.close > exit_high:
                return f"Close 1H ({c_now.close:,.2f}) phá đỉnh Donchian {self.exit_lookback}H ({exit_high:,.2f})"
        return None
