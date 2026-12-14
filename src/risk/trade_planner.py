"""
TradePlanner: chuyển `SignalCandidate` thành `TradePlan` hoàn chỉnh cho BTC H2B-V2
và quản lý vòng đời lệnh (`SL_HIT`, `SIGNAL_EXIT`, `EXPIRED`).

Quy tắc rủi ro:
- SL cứng theo biến động: `SL_Dist = sl_atr_mult * ATR(14)_1H` (từ chối nếu `< min_sl_pct`).
- Hỗ trợ `risk_pct_override` động từ Trạm 6 (EWMA Volatility Targeting) và khóa trần
  đòn bẩy vật lý `max_leverage` (mặc định <= 2.0x).
- Không chốt lời cố định: thoát lệnh khi chạm SL cứng, phá kênh Donchian (`SIGNAL_EXIT`)
  hoặc vượt `max_holding_bars` (`EXPIRED`).
- `signal_id` tất định theo mốc đóng nến UTC (`BTCUSDT-H2BV2-YYYYMMDD-HHMM`) để chống trùng.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from src.models import Candle, Direction, SignalCandidate, TradePlan, TradeStatus


class TradePlanner:
    def __init__(self, cfg: Dict[str, Any], risk_pct: float = 0.50, entry_tf_sec: int = 3600):
        self.risk_pct: float = float(risk_pct)
        self.entry_tf_sec: int = int(entry_tf_sec)
        self.sl_atr_mult: float = float(cfg.get("sl_atr_mult", 2.5))
        self.min_sl_pct: float = float(cfg.get("min_sl_pct", 0.0))
        raw_max_lev = cfg.get("max_leverage")
        self.max_leverage: Optional[float] = float(raw_max_lev) if raw_max_lev is not None else None
        self.tp1_rr: float = float(cfg.get("tp1_rr", 2.0))
        self.tp2_rr: float = float(cfg.get("tp2_rr", 6.0))
        self.max_active_signals: int = int(cfg.get("max_active_signals", 1))
        self.cooldown_bars_after_close: int = int(cfg.get("cooldown_bars_after_close", 1))
        self.max_holding_bars: int = int(cfg.get("max_holding_bars", 1440))

    def build_plan(
        self,
        candidate: SignalCandidate,
        recent_1h_candles: Optional[List[Candle]] = None,
        display_symbol: str = "BTCUSDT",
    ) -> Optional[TradePlan]:
        """Tính Entry, SL theo ATR và định cỡ rủi ro có trần đòn bẩy."""
        del recent_1h_candles  # Giữ tương thích chữ ký với Engine/Runner
        if candidate.atr_1h <= 0:
            return None

        entry = candidate.entry_price
        atr_val = candidate.atr_1h
        risk_dist = self.sl_atr_mult * atr_val
        if risk_dist <= 0:
            return None
        if self.min_sl_pct > 0 and entry > 0 and (risk_dist / entry) < self.min_sl_pct:
            return None

        sign = 1.0 if candidate.direction == Direction.BUY else -1.0
        sl = entry - sign * risk_dist
        tp1 = entry + sign * self.tp1_rr * risk_dist
        tp2 = entry + sign * self.tp2_rr * risk_dist

        base_risk_pct = (
            float(candidate.risk_pct_override)
            if candidate.risk_pct_override is not None
            else self.risk_pct
        )
        effective_risk_pct = base_risk_pct
        if self.max_leverage is not None and self.max_leverage > 0 and entry > 0:
            max_risk_by_lev = self.max_leverage * (risk_dist / entry) * 100.0
            effective_risk_pct = min(base_risk_pct, max_risk_by_lev)

        close_dt = datetime.fromtimestamp(candidate.timestamp + self.entry_tf_sec, tz=timezone.utc)
        signal_id = f"{display_symbol}-{candidate.signal_tag}-{close_dt.strftime('%Y%m%d-%H%M')}"

        return TradePlan(
            signal_id=signal_id,
            symbol=display_symbol,
            direction=candidate.direction,
            timestamp=candidate.timestamp,
            entry=round(entry, 2),
            stop_loss=round(sl, 2),
            tp1=round(tp1, 2),
            tp2=round(tp2, 2),
            risk_distance=round(risk_dist, 2),
            atr_1h=round(atr_val, 2),
            rr_tp1=self.tp1_rr,
            rr_tp2=self.tp2_rr,
            confidence=candidate.confidence,
            trend_summary=candidate.trend_summary,
            setup_reason=candidate.setup_reason,
            strategy_name=candidate.strategy_name,
            strategy_label=candidate.strategy_label,
            risk_pct=round(effective_risk_pct, 4) if self.max_leverage is not None else effective_risk_pct,
            status=TradeStatus.ACTIVE,
        )

    def evaluate_active_trade(
        self,
        trade: TradePlan,
        candle: Candle,
        tp1_close_ratio: float = 0.0,
    ) -> Optional[TradeStatus]:
        """Cập nhật vòng đời lệnh đang mở trên nến 1H mới đóng (`SL_HIT` ưu tiên trước, sau đó `EXPIRED`)."""
        del tp1_close_ratio  # H2B-V2 dùng signal_exit, không chốt từng phần tại TP1
        if not trade.is_open or candle.timestamp <= trade.timestamp:
            return None

        trade.bars_held += 1
        is_buy = trade.direction == Direction.BUY
        hit_sl = candle.low <= trade.stop_loss if is_buy else candle.high >= trade.stop_loss
        if hit_sl:
            trade.status = TradeStatus.SL_HIT
            trade.closed_time = candle.timestamp + self.entry_tf_sec
            trade.exit_price = trade.stop_loss
            trade.realized_r = -1.0
            return TradeStatus.SL_HIT

        if trade.bars_held >= self.max_holding_bars:
            trade.closed_time = candle.timestamp + self.entry_tf_sec
            trade.exit_price = candle.close
            price_diff = (candle.close - trade.entry) if is_buy else (trade.entry - candle.close)
            close_r = price_diff / trade.risk_distance if trade.risk_distance > 0 else 0.0
            trade.realized_r = round(close_r, 4)
            trade.status = TradeStatus.EXPIRED
            return TradeStatus.EXPIRED

        return None

    def close_on_signal_exit(
        self,
        trade: TradePlan,
        exit_price: float,
        closed_time: int,
    ) -> TradeStatus:
        """Đóng lệnh chủ động khi chiến lược phát tín hiệu thoát (phá kênh Donchian 36H)."""
        is_buy = trade.direction == Direction.BUY
        price_diff = (exit_price - trade.entry) if is_buy else (trade.entry - exit_price)
        close_r = price_diff / trade.risk_distance if trade.risk_distance > 0 else 0.0
        trade.status = TradeStatus.SIGNAL_EXIT
        trade.exit_price = round(exit_price, 2)
        trade.closed_time = closed_time
        trade.realized_r = round(close_r, 4)
        return TradeStatus.SIGNAL_EXIT
