"""
Chiến lược Crypto CTA Turtle Donchian ngắn hạn dành cho Bitcoin (BTCUSDT - khung 1H, 24/7):
- Hỗ trợ cả 2 chiều LONG (BUY) và SHORT (SELL) để kiếm lợi nhuận ở cả chu kỳ tăng lẫn sập mạnh.
- Triết lý: không tối ưu Win Rate (~26–29%) mà tối ưu kỳ vọng dương lớn & lợi nhuận ròng (fat-tail).
- Cơ chế vào lệnh (chống lookahead tuyệt đối, chỉ dùng các nến đã đóng trước đó):
  * BUY  khi nến 1H đóng cửa vượt đỉnh cao nhất `entry_lookback` nến trước đó (vd 96h hoặc 72h).
  * SELL khi nến 1H đóng cửa thủng đáy thấp nhất `entry_lookback` nến trước đó.
  * Tùy chọn bộ lọc xu hướng 4H (`require_4h_trend=True` cho nhánh CORE):
      BUY  chỉ khi 4H Close > EMA50_4H > EMA200_4H
      SELL chỉ khi 4H Close < EMA50_4H < EMA200_4H
- Cơ chế quản lý rủi ro & thoát lệnh chủ động (`should_exit`):
  * Hard Stop Loss ban đầu = `sl_atr_mult * ATR(14)` (2.5 ATR) + giới hạn đòn bẩy tối đa (`max_leverage`).
  * Không chốt non theo TP cố định; giữ lệnh cho đến khi nến 1H đóng cửa phá vỡ kênh ngược chiều
    `exit_lookback` nến trước đó (36h Donchian Exit) -> ăn trọn các con sóng 5R–20R của BTC!
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from src.models import Direction, MarketContext, SignalCandidate, TradePlan
from src.strategy.base import BaseStrategy


class BtcTurtleBreakoutStrategy(BaseStrategy):
    def __init__(
        self,
        cfg: Dict[str, Any],
        name: str = "btc_turtle_4h",
        label: str = "BTC TURTLE 4H",
        tag: str = "BTC96",
    ):
        self.name = name
        self.label = label
        self.tag = tag

        self.entry_lookback: int = int(cfg.get("entry_lookback", 96))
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

        # Cần ít nhất `entry_lookback + 1` nến (N nến trước + nến hiện tại)
        if len(ctx.recent_1h_candles) < self.entry_lookback + 1:
            return None

        prev_bars = ctx.recent_1h_candles[-(self.entry_lookback + 1) : -1]
        donchian_high = max(b.high for b in prev_bars)
        donchian_low = min(b.low for b in prev_bars)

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
        if up_allowed and c_now.close > donchian_high:
            direction = Direction.BUY
            setup_reason = (
                f"Phá vỡ đỉnh Donchian {self.entry_lookback}H ({donchian_high:,.2f}); "
                f"thoát chủ động khi đóng dưới đáy {self.exit_lookback}H"
            )
        elif dn_allowed and c_now.close < donchian_low:
            direction = Direction.SELL
            setup_reason = (
                f"Phá vỡ đáy Donchian {self.entry_lookback}H ({donchian_low:,.2f}); "
                f"thoát chủ động khi đóng trên đỉnh {self.exit_lookback}H"
            )

        if direction is None:
            return None

        confidence = 0.78 if self.require_4h_trend else 0.68
        return SignalCandidate(
            symbol=ctx.symbol,
            direction=direction,
            timestamp=c_now.timestamp,
            entry_price=c_now.close,
            atr_1h=atr_val,
            confidence=confidence,
            trend_summary=trend_note,
            setup_reason=setup_reason,
            strategy_name=self.name,
            strategy_label=self.label,
            signal_tag=self.tag,
        )

    def should_exit(self, ctx: MarketContext, trade: TradePlan) -> Optional[str]:
        """
        Kiểm tra tín hiệu thoát lệnh chủ động theo kênh Donchian `exit_lookback` nến trước đó.
        Chỉ kích hoạt cho các nến đến SAU nến mở vị thế.
        """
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
