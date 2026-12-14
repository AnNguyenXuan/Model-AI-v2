"""Các cấu trúc dữ liệu (Domain Models) dùng chung cho toàn bộ pipeline Multi-Engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class Direction(Enum):
    BUY = "BUY"
    SELL = "SELL"


class TradeStatus(Enum):
    ACTIVE = "ACTIVE"       # Đang mở, chưa chạm TP1 hay SL
    TP1_HIT = "TP1_HIT"     # Đã chạm TP1 (chốt một phần, SL dời về Breakeven nếu bật)
    TP2_HIT = "TP2_HIT"     # Đã hoàn tất TP2
    SL_HIT = "SL_HIT"       # Đã chạm Stop Loss ban đầu
    BE_HIT = "BE_HIT"       # Sau khi chạm TP1, giá quay lại Entry (hòa vốn phần còn lại)
    SIGNAL_EXIT = "SIGNAL_EXIT"  # Đóng lệnh chủ động theo tín hiệu thoát chiến lược (vd phá kênh Donchian)
    EXPIRED = "EXPIRED"     # Quá thời gian nắm giữ tối đa -> đóng theo giá đóng cửa


@dataclass(frozen=True)
class Candle:
    """Một nến OHLCV chuẩn hóa theo mốc thời gian mở nến (UTC epoch seconds)."""

    timestamp: int
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0
    quote_volume: float = 0.0
    trades: int = 0
    taker_buy_volume: float = 0.0
    taker_buy_quote_volume: float = 0.0
    open_interest: float = 0.0
    funding_rate: float = 0.0

    @property
    def net_taker_usd_delta(self) -> float:
        """Dòng tiền chủ động ròng bằng USD: ưu tiên công thức chính xác từ `taker_buy_quote_volume`."""
        if self.taker_buy_quote_volume > 0.0:
            return 2.0 * self.taker_buy_quote_volume - self.quote_volume
        if self.volume > 0.0 and self.quote_volume > 0.0:
            return self.quote_volume * (2.0 * self.taker_buy_volume / self.volume - 1.0)
        return 0.0

    @property
    def range(self) -> float:
        return self.high - self.low

    @property
    def body(self) -> float:
        return abs(self.close - self.open)

    @property
    def is_bullish(self) -> bool:
        return self.close > self.open

    @property
    def is_bearish(self) -> bool:
        return self.close < self.open


@dataclass
class MarketContext:
    """
    Trạng thái thị trường đa khung tại đúng thời điểm đóng nến 1H.
    Mọi dữ liệu 4H và 1D truyền vào ĐÃ ĐƯỢC ĐẢM BẢO là nến đã đóng trước hoặc
    cùng thời điểm đóng nến 1H (không có lookahead bias).
    """

    symbol: str
    candle_1h: Candle
    features_1h: Dict[str, Any]
    recent_1h_candles: List[Candle]
    candle_4h: Optional[Candle] = None
    features_4h: Dict[str, Any] = field(default_factory=dict)
    recent_4h_candles: List[Candle] = field(default_factory=list)
    recent_4h_ema_fast: List[Optional[float]] = field(default_factory=list)
    candle_1d: Optional[Candle] = None
    features_1d: Dict[str, Any] = field(default_factory=dict)
    features_1d_prev: Dict[str, Any] = field(default_factory=dict)
    recent_1d_candles: List[Candle] = field(default_factory=list)


@dataclass
class SignalCandidate:
    """Tín hiệu thô do một Strategy Engine phát hiện trước khi TradePlanner tính SL/TP."""

    symbol: str
    direction: Direction
    timestamp: int
    entry_price: float
    atr_1h: float  # ATR tham chiếu theo khung của chiến lược (4H hoặc 1D) dùng đặt SL
    confidence: float
    trend_summary: str
    setup_reason: str
    strategy_name: str = "btc_h2b_v2_orderflow"
    strategy_label: str = "BTC H2B-V2 QUANT"
    signal_tag: str = "H2BV2"
    risk_pct_override: Optional[float] = None


@dataclass
class TradePlan:
    """Kế hoạch giao dịch đầy đủ (Entry, SL, TP1, TP2, R:R) sẵn sàng gửi Telegram / Backtest."""

    signal_id: str
    symbol: str
    direction: Direction
    timestamp: int
    entry: float
    stop_loss: float
    tp1: float
    tp2: float
    risk_distance: float
    atr_1h: float
    rr_tp1: float
    rr_tp2: float
    confidence: float
    trend_summary: str
    setup_reason: str
    strategy_name: str = "btc_h2b_v2_orderflow"
    strategy_label: str = "BTC H2B-V2 QUANT"
    risk_pct: float = 0.50
    status: TradeStatus = TradeStatus.ACTIVE
    tp1_hit_time: Optional[int] = None
    closed_time: Optional[int] = None
    exit_price: Optional[float] = None
    realized_r: Optional[float] = None
    bars_held: int = 0

    @property
    def is_open(self) -> bool:
        return self.status in (TradeStatus.ACTIVE, TradeStatus.TP1_HIT)
