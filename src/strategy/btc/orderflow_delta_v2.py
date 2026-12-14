"""
Chiến lược H2B V2 — 6-Station Order-Flow & Derivatives Microstructure Engine (1H + 4H).

Kế thừa lõi Trạm 1, Trạm 2 và thoát kênh Donchian từ `BtcOrderFlowDeltaStrategy`, bổ sung:
- Trạm 3 (Chống hấp thụ Limit): Close Location Efficiency >= `min_close_efficiency` (0.50).
- Trạm 4 (Chống FOMO đòn bẩy): Open Interest 24H Change < `max_oi_24h_change_pct` (+3.5%).
- Trạm 5 (Chi phí nuôi lệnh): Funding 8H ngược chiều <= `max_adverse_funding_8h` (+3 bps).
- Trạm 6 (Định cỡ thích nghi): EWMA RiskMetrics Volatility Targeting (lambda = 0.94).
"""

from __future__ import annotations

import math
from typing import Any, Dict, Optional

from src.models import Direction, MarketContext, SignalCandidate
from src.strategy.btc.orderflow_delta import BtcOrderFlowDeltaStrategy

_HOURS_PER_YEAR = 365.0 * 24.0


class BtcOrderFlowDeltaV2Strategy(BtcOrderFlowDeltaStrategy):
    def __init__(
        self,
        cfg: Dict[str, Any],
        name: str = "btc_h2b_v2_orderflow",
        label: str = "BTC H2B V2 QUANT",
        tag: str = "H2BV2",
    ):
        super().__init__(cfg, name=name, label=label, tag=tag)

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

    def compute_ewma_annualized_vol(self, ctx: MarketContext) -> Optional[float]:
        """Tính độ biến động điều kiện năm hóa (8,760 giờ/năm) bằng EWMA RiskMetrics trên chuỗi nến 1H."""
        bars = ctx.recent_1h_candles
        if len(bars) < 25:
            return None
        lam = self.ewma_lambda
        r0 = math.log(bars[1].close / bars[0].close) if (bars[1].close > 0 and bars[0].close > 0) else 0.0
        var_t = r0 * r0 if r0 != 0.0 else 1e-6
        for k in range(2, len(bars)):
            c_prev, c_cur = bars[k - 1].close, bars[k].close
            if c_prev > 0 and c_cur > 0:
                r = math.log(c_cur / c_prev)
                var_t = lam * var_t + (1.0 - lam) * (r * r)
        return math.sqrt(max(var_t, 1e-12) * _HOURS_PER_YEAR)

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
        trend = self._resolve_4h_trend(ctx)
        if trend is None:
            return None
        up_allowed, dn_allowed, trend_note = trend

        # --- TRẠM 2: ĐỘNG CƠ LÕI 24H NET TAKER USD DELTA Z-SCORE ---
        z_val = self.compute_current_zscore(ctx)
        if z_val is None:
            return None

        if up_allowed and z_val >= self.zscore_threshold:
            direction = Direction.BUY
        elif dn_allowed and z_val <= -self.zscore_threshold:
            direction = Direction.SELL
        else:
            return None

        # --- TRẠM 3: CHỐNG BẪY HẤP THỤ SỔ LỆNH (CLOSE EFFICIENCY) ---
        close_eff = 1.0
        if c_now.range > 0:
            close_eff = (
                (c_now.close - c_now.low) / c_now.range
                if direction == Direction.BUY
                else (c_now.high - c_now.close) / c_now.range
            )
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
