"""
Chiến lược H2b — Binance Order-Flow Net Taker USD Delta (khung 1H + lọc xu hướng 4H):
- Tận dụng trường `quote_volume` và `taker_buy_volume` thực tế từ Binance Klines API.
- Tính dòng tiền chủ động ròng bằng USD trên mỗi nến 1H:
      signed_usd_delta = quote_volume * (2 * taker_buy_volume / volume - 1)
- Cộng dồn trên cửa sổ `delta_window_bars` (mặc định 24h) rồi chuẩn hóa Z-score so với
  `zscore_window_bars` (mặc định 168h = 7 ngày) trước đó (tuyệt đối không lookahead).
- Vào lệnh:
  * BUY  khi 4H Close > EMA50_4H > EMA200_4H VÀ Z-score >= `zscore_threshold` (2.0)
  * SELL khi 4H Close < EMA50_4H < EMA200_4H VÀ Z-score <= -`zscore_threshold` (-2.0)
- Thoát lệnh chủ động (`should_exit`):
  * Đóng khi nến 1H đóng cửa phá vỡ kênh Donchian `exit_lookback` (36h) ngược chiều.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Optional

from src.models import Direction, MarketContext, SignalCandidate, TradePlan
from src.strategy.base import BaseStrategy


class BtcOrderFlowDeltaStrategy(BaseStrategy):
    def __init__(
        self,
        cfg: Dict[str, Any],
        name: str = "btc_h2b_orderflow",
        label: str = "BTC H2B DELTA",
        tag: str = "H2B24",
    ):
        self.name = name
        self.label = label
        self.tag = tag

        self.delta_window_bars: int = int(cfg.get("delta_window_bars", 24))
        self.zscore_window_bars: int = int(cfg.get("zscore_window_bars", 168))
        self.zscore_threshold: float = float(cfg.get("zscore_threshold", 2.0))
        self.exit_lookback: int = int(cfg.get("exit_lookback", 36))
        self.require_4h_trend: bool = bool(cfg.get("require_4h_trend", True))
        self.allow_long: bool = bool(cfg.get("allow_long", True))
        self.allow_short: bool = bool(cfg.get("allow_short", True))
        self.min_atr_pct: float = float(cfg.get("min_atr_pct", 0.001))

        self._last_eval_ts: int = -1

    def get_last_eval_ts(self) -> int:
        return self._last_eval_ts

    def set_last_eval_ts(self, ts: int) -> None:
        self._last_eval_ts = ts

    def compute_current_zscore(self, ctx: MarketContext) -> Optional[float]:
        """Tính Z-score của Net Taker USD Delta cộng dồn `delta_window_bars` so với `zscore_window_bars` trước đó."""
        bars = ctx.recent_1h_candles
        needed = self.delta_window_bars + self.zscore_window_bars
        if len(bars) < needed:
            return None

        # Chỉ dùng đúng đoạn cuối dài `needed` nến
        window = bars[-needed:]
        signed_q = []
        for b in window:
            if b.volume <= 0 or b.quote_volume <= 0:
                signed_q.append(0.0)
            else:
                ratio = b.taker_buy_volume / b.volume
                signed_q.append(b.quote_volume * (2.0 * ratio - 1.0))

        # Tổng trượt `delta_window_bars` bằng prefix sum
        ps = [0.0] * (len(signed_q) + 1)
        for idx, val in enumerate(signed_q):
            ps[idx + 1] = ps[idx] + val

        dw = self.delta_window_bars
        # Có đúng `zscore_window_bars + 1` giá trị rolling: `zscore_window_bars` giá trị trước + 1 giá trị hiện tại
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

        z_val = self.compute_current_zscore(ctx)
        if z_val is None:
            return None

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

        direction: Optional[Direction] = None
        setup_reason = ""
        if up_allowed and z_val >= self.zscore_threshold:
            direction = Direction.BUY
            setup_reason = (
                f"Dòng tiền mua chủ động {self.delta_window_bars}H bùng nổ Z={z_val:+.2f} "
                f"(>= {self.zscore_threshold:.2f}); thoát khi đóng dưới đáy Donchian {self.exit_lookback}H"
            )
        elif dn_allowed and z_val <= -self.zscore_threshold:
            direction = Direction.SELL
            setup_reason = (
                f"Dòng tiền bán chủ động {self.delta_window_bars}H bùng nổ Z={z_val:+.2f} "
                f"(<= -{self.zscore_threshold:.2f}); thoát khi đóng trên đỉnh Donchian {self.exit_lookback}H"
            )

        if direction is None:
            return None

        return SignalCandidate(
            symbol=ctx.symbol,
            direction=direction,
            timestamp=c_now.timestamp,
            entry_price=c_now.close,
            atr_1h=atr_val,
            confidence=0.80 if self.require_4h_trend else 0.70,
            trend_summary=trend_note,
            setup_reason=setup_reason,
            strategy_name=self.name,
            strategy_label=self.label,
            signal_tag=self.tag,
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
