"""
TradePlanner: biến SignalCandidate thành TradePlan hoàn chỉnh với Entry, SL, TP1, TP2.

Quy tắc SL/TP cho Vàng (XAUUSD):
- SL đặt ngoài đáy/đỉnh cấu trúc (Swing Low / Swing High trong `swing_lookback_bars` nến 1H)
  cộng thêm vùng đệm `sl_atr_buffer * ATR(14)` để chống râu quét thanh khoản của Vàng.
- Ràng buộc biên độ SL:
  * Nếu SL quá sát (< `min_sl_atr * ATR`) -> nới ra bằng `min_sl_atr * ATR`.
  * Nếu SL quá xa (> `max_sl_atr * ATR`) -> TỪ CHỐI tín hiệu (tránh rủi ro quá lớn).
- TP1 = `tp1_rr * R` (mặc định 1.5R), TP2 = `tp2_rr * R` (mặc định 2.5R).
- Signal ID mang tính tất định theo mốc đóng nến (`XAU-YYYYMMDD-HHMM`) để chống trùng tuyệt đối.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from src.models import Candle, Direction, SignalCandidate, TradePlan, TradeStatus


class TradePlanner:
    def __init__(self, cfg: Dict[str, Any], risk_pct: float = 0.75, entry_tf_sec: int = 3600):
        self.risk_pct: float = float(risk_pct)
        self.entry_tf_sec: int = int(entry_tf_sec)
        self.sl_mode: str = str(cfg.get("sl_mode", "atr")).lower()  # atr | swing
        self.exit_mode: str = str(cfg.get("exit_mode", "fixed_tp")).lower()  # fixed_tp | signal_exit
        self.sl_atr_mult: float = float(cfg.get("sl_atr_mult", 2.5))
        self.swing_lookback_bars: int = int(cfg.get("swing_lookback_bars", 8))
        self.sl_atr_buffer: float = float(cfg.get("sl_atr_buffer", 0.5))
        self.min_sl_atr: float = float(cfg.get("min_sl_atr", 1.0))
        self.max_sl_atr: float = float(cfg.get("max_sl_atr", 3.0))
        self.min_sl_pct: float = float(cfg.get("min_sl_pct", 0.0))
        raw_max_lev = cfg.get("max_leverage")
        self.max_leverage: Optional[float] = float(raw_max_lev) if raw_max_lev is not None else None
        self.tp1_rr: float = float(cfg.get("tp1_rr", 1.2))
        self.tp2_rr: float = float(cfg.get("tp2_rr", 3.0))
        self.move_sl_to_be_at_tp1: bool = bool(cfg.get("move_sl_to_be_at_tp1", False))
        self.max_active_signals: int = int(cfg.get("max_active_signals", 1))
        self.cooldown_bars_after_close: int = int(cfg.get("cooldown_bars_after_close", 4))
        self.max_holding_bars: int = int(cfg.get("max_holding_bars", 240))

    def build_plan(
        self,
        candidate: SignalCandidate,
        recent_1h_candles: List[Candle],
        display_symbol: str = "XAUUSD",
    ) -> Optional[TradePlan]:
        """Tính Entry, SL, TP1, TP2. Trả về `None` nếu khoảng cách SL vượt ngưỡng an toàn."""
        if candidate.atr_1h <= 0:
            return None

        entry = candidate.entry_price
        atr_val = candidate.atr_1h

        if self.sl_mode == "atr":
            risk_dist = self.sl_atr_mult * atr_val
            if risk_dist <= 0:
                return None
            if candidate.direction == Direction.BUY:
                sl = entry - risk_dist
                tp1 = entry + self.tp1_rr * risk_dist
                tp2 = entry + self.tp2_rr * risk_dist
            else:
                sl = entry + risk_dist
                tp1 = entry - self.tp1_rr * risk_dist
                tp2 = entry - self.tp2_rr * risk_dist
        else:
            if not recent_1h_candles:
                return None
            window = recent_1h_candles[-self.swing_lookback_bars :]
            min_dist = self.min_sl_atr * atr_val
            max_dist = self.max_sl_atr * atr_val

            if candidate.direction == Direction.BUY:
                swing_low = min(c.low for c in window)
                raw_sl = swing_low - self.sl_atr_buffer * atr_val
                risk_dist = entry - raw_sl
                if risk_dist <= 0:
                    return None
                if risk_dist < min_dist:
                    risk_dist = min_dist
                    sl = entry - risk_dist
                elif risk_dist > max_dist:
                    return None
                else:
                    sl = raw_sl

                tp1 = entry + self.tp1_rr * risk_dist
                tp2 = entry + self.tp2_rr * risk_dist
            else:
                swing_high = max(c.high for c in window)
                raw_sl = swing_high + self.sl_atr_buffer * atr_val
                risk_dist = raw_sl - entry
                if risk_dist <= 0:
                    return None
                if risk_dist < min_dist:
                    risk_dist = min_dist
                    sl = entry + risk_dist
                elif risk_dist > max_dist:
                    return None
                else:
                    sl = raw_sl

                tp1 = entry - self.tp1_rr * risk_dist
                tp2 = entry - self.tp2_rr * risk_dist

        if self.min_sl_pct > 0 and entry > 0 and (risk_dist / entry) < self.min_sl_pct:
            return None

        base_risk_pct = (
            float(candidate.risk_pct_override)
            if candidate.risk_pct_override is not None
            else self.risk_pct
        )
        effective_risk_pct = base_risk_pct
        if self.max_leverage is not None and self.max_leverage > 0 and entry > 0:
            sl_pct = risk_dist / entry
            max_risk_by_lev = self.max_leverage * sl_pct * 100.0
            effective_risk_pct = min(base_risk_pct, max_risk_by_lev)

        # Tạo signal_id gắn theo mã nhánh + thời điểm đóng nến entry (UTC) để chống trùng từng nhánh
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
        tp1_close_ratio: float = 0.5,
    ) -> Optional[TradeStatus]:
        """
        Cập nhật vòng đời của một `TradePlan` đang mở dựa trên nến 1H mới đóng.

        Nguyên tắc bảo thủ (worst-case):
        - Nếu trong cùng 1 nến, giá chạm cả SL lẫn TP -> luôn tính chạm SL trước.
        - Trả về trạng thái MỚI nếu có thay đổi sự kiện (TP1_HIT, TP2_HIT, SL_HIT,
          BE_HIT, EXPIRED), ngược lại trả về `None`.
        """
        if not trade.is_open:
            return None

        # Chỉ kiểm tra các nến ĐẾN SAU nến vào lệnh
        if candle.timestamp <= trade.timestamp:
            return None

        trade.bars_held += 1
        is_buy = trade.direction == Direction.BUY
        rem_ratio = 1.0 - tp1_close_ratio

        if self.exit_mode == "signal_exit":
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

        if trade.status == TradeStatus.ACTIVE:
            hit_sl = candle.low <= trade.stop_loss if is_buy else candle.high >= trade.stop_loss
            hit_tp1 = candle.high >= trade.tp1 if is_buy else candle.low <= trade.tp1
            hit_tp2 = candle.high >= trade.tp2 if is_buy else candle.low <= trade.tp2

            # Bảo thủ: ưu tiên kiểm tra SL trước
            if hit_sl:
                trade.status = TradeStatus.SL_HIT
                trade.closed_time = candle.timestamp + self.entry_tf_sec
                trade.exit_price = trade.stop_loss
                trade.realized_r = -1.0
                return TradeStatus.SL_HIT

            if hit_tp2:
                trade.status = TradeStatus.TP2_HIT
                trade.tp1_hit_time = candle.timestamp + self.entry_tf_sec
                trade.closed_time = candle.timestamp + self.entry_tf_sec
                trade.exit_price = trade.tp2
                trade.realized_r = round(tp1_close_ratio * trade.rr_tp1 + rem_ratio * trade.rr_tp2, 4)
                return TradeStatus.TP2_HIT

            if hit_tp1:
                trade.status = TradeStatus.TP1_HIT
                trade.tp1_hit_time = candle.timestamp + self.entry_tf_sec
                return TradeStatus.TP1_HIT

        elif trade.status == TradeStatus.TP1_HIT:
            effective_sl = trade.entry if self.move_sl_to_be_at_tp1 else trade.stop_loss
            hit_stop = candle.low <= effective_sl if is_buy else candle.high >= effective_sl
            hit_tp2 = candle.high >= trade.tp2 if is_buy else candle.low <= trade.tp2

            if hit_stop:
                if self.move_sl_to_be_at_tp1:
                    trade.status = TradeStatus.BE_HIT
                    trade.exit_price = trade.entry
                    trade.realized_r = round(tp1_close_ratio * trade.rr_tp1, 4)
                else:
                    trade.status = TradeStatus.SL_HIT
                    trade.exit_price = trade.stop_loss
                    trade.realized_r = round(tp1_close_ratio * trade.rr_tp1 - rem_ratio * 1.0, 4)
                trade.closed_time = candle.timestamp + self.entry_tf_sec
                return trade.status

            if hit_tp2:
                trade.status = TradeStatus.TP2_HIT
                trade.closed_time = candle.timestamp + self.entry_tf_sec
                trade.exit_price = trade.tp2
                trade.realized_r = round(tp1_close_ratio * trade.rr_tp1 + rem_ratio * trade.rr_tp2, 4)
                return TradeStatus.TP2_HIT

        # Kiểm tra hết hạn nắm giữ tối đa
        if trade.bars_held >= self.max_holding_bars:
            trade.closed_time = candle.timestamp + self.entry_tf_sec
            trade.exit_price = candle.close
            price_diff = (candle.close - trade.entry) if is_buy else (trade.entry - candle.close)
            close_r = price_diff / trade.risk_distance if trade.risk_distance > 0 else 0.0
            if trade.status == TradeStatus.TP1_HIT:
                trade.realized_r = round(tp1_close_ratio * trade.rr_tp1 + rem_ratio * close_r, 4)
            else:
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
        """Đóng lệnh chủ động khi chiến lược phát tín hiệu thoát (vd phá kênh Donchian 36H)."""
        is_buy = trade.direction == Direction.BUY
        price_diff = (exit_price - trade.entry) if is_buy else (trade.entry - exit_price)
        close_r = price_diff / trade.risk_distance if trade.risk_distance > 0 else 0.0
        trade.status = TradeStatus.SIGNAL_EXIT
        trade.exit_price = round(exit_price, 2)
        trade.closed_time = closed_time
        trade.realized_r = round(close_r, 4)
        return TradeStatus.SIGNAL_EXIT
