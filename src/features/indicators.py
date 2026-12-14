"""
Các chỉ báo kỹ thuật thuần túy, hoàn toàn nhân quả (causal — chỉ dùng dữ liệu <= i,
tuyệt đối không lookahead bias).

Giá trị đầu ra luôn là `None` cho các nến chưa đủ dữ liệu warm-up.
"""

from __future__ import annotations

from typing import Dict, List, Optional

from src.models import Candle


def ema(candles: List[Candle], period: int) -> List[Optional[float]]:
    """Exponential Moving Average (EMA) khởi tạo bằng SMA của `period` nến đầu."""
    n = len(candles)
    result: List[Optional[float]] = [None] * n
    if period <= 0:
        raise ValueError("period phải > 0")
    if n < period:
        return result

    closes = [c.close for c in candles]
    k = 2.0 / (period + 1)
    sma = sum(closes[:period]) / period
    result[period - 1] = sma

    prev = sma
    for i in range(period, n):
        cur = closes[i] * k + prev * (1.0 - k)
        result[i] = cur
        prev = cur
    return result


def rsi(candles: List[Candle], period: int = 14) -> List[Optional[float]]:
    """RSI chuẩn Wilder (không lookahead)."""
    n = len(candles)
    result: List[Optional[float]] = [None] * n
    if period <= 0:
        raise ValueError("period phải > 0")
    if n <= period:
        return result

    closes = [c.close for c in candles]
    gains = [0.0] * (n - 1)
    losses = [0.0] * (n - 1)
    for i in range(1, n):
        change = closes[i] - closes[i - 1]
        gains[i - 1] = max(change, 0.0)
        losses[i - 1] = max(-change, 0.0)

    def _calc(avg_g: float, avg_l: float) -> float:
        if avg_l == 0.0:
            return 50.0 if avg_g == 0.0 else 100.0
        rs = avg_g / avg_l
        return 100.0 - (100.0 / (1.0 + rs))

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    result[period] = _calc(avg_gain, avg_loss)

    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        result[i + 1] = _calc(avg_gain, avg_loss)

    return result


def atr(candles: List[Candle], period: int = 14) -> List[Optional[float]]:
    """
    Average True Range (ATR) chuẩn Wilder — chỉ báo sống còn cho Vàng để đo
    biên độ biến động, lọc tin sốc và đặt vùng đệm SL.
    """
    n = len(candles)
    result: List[Optional[float]] = [None] * n
    if period <= 0:
        raise ValueError("period phải > 0")
    if n < period:
        return result

    tr: List[float] = [0.0] * n
    tr[0] = candles[0].high - candles[0].low
    for i in range(1, n):
        h = candles[i].high
        l = candles[i].low
        prev_c = candles[i - 1].close
        tr[i] = max(h - l, abs(h - prev_c), abs(l - prev_c))

    first_atr = sum(tr[:period]) / period
    result[period - 1] = first_atr

    prev_atr = first_atr
    for i in range(period, n):
        cur_atr = (prev_atr * (period - 1) + tr[i]) / period
        result[i] = cur_atr
        prev_atr = cur_atr

    return result


def adx(candles: List[Candle], period: int = 14) -> List[Optional[float]]:
    """
    Average Directional Index (ADX) chuẩn Wilder để lọc trạng thái thị trường
    (Trending vs Sideways). Giá trị >= 20 cho thấy có xu hướng rõ ràng.
    """
    n = len(candles)
    result: List[Optional[float]] = [None] * n
    if period <= 0:
        raise ValueError("period phải > 0")
    if n < 2 * period:
        return result

    tr_list: List[float] = [0.0] * n
    plus_dm: List[float] = [0.0] * n
    minus_dm: List[float] = [0.0] * n

    for i in range(1, n):
        up_move = candles[i].high - candles[i - 1].high
        down_move = candles[i - 1].low - candles[i].low

        plus_dm[i] = up_move if (up_move > down_move and up_move > 0.0) else 0.0
        minus_dm[i] = down_move if (down_move > up_move and down_move > 0.0) else 0.0

        h, l, prev_c = candles[i].high, candles[i].low, candles[i - 1].close
        tr_list[i] = max(h - l, abs(h - prev_c), abs(l - prev_c))

    smoothed_tr = sum(tr_list[1 : period + 1])
    smoothed_plus = sum(plus_dm[1 : period + 1])
    smoothed_minus = sum(minus_dm[1 : period + 1])

    dx_values: List[float] = []

    def _dx(s_tr: float, s_plus: float, s_minus: float) -> float:
        if s_tr == 0.0:
            return 0.0
        p_di = 100.0 * (s_plus / s_tr)
        m_di = 100.0 * (s_minus / s_tr)
        denom = p_di + m_di
        return 0.0 if denom == 0.0 else 100.0 * abs(p_di - m_di) / denom

    dx_values.append(_dx(smoothed_tr, smoothed_plus, smoothed_minus))

    prev_adx: Optional[float] = None
    for i in range(period + 1, n):
        smoothed_tr = smoothed_tr - (smoothed_tr / period) + tr_list[i]
        smoothed_plus = smoothed_plus - (smoothed_plus / period) + plus_dm[i]
        smoothed_minus = smoothed_minus - (smoothed_minus / period) + minus_dm[i]
        dx = _dx(smoothed_tr, smoothed_plus, smoothed_minus)

        if prev_adx is None:
            dx_values.append(dx)
            if len(dx_values) == period:
                prev_adx = sum(dx_values) / period
                result[i] = prev_adx
        else:
            prev_adx = (prev_adx * (period - 1) + dx) / period
            result[i] = prev_adx

    return result


def macd(
    candles: List[Candle], fast: int = 12, slow: int = 26, signal: int = 9
) -> Dict[str, List[Optional[float]]]:
    """
    MACD trả về dict 3 series (`line`, `signal`, `hist`) để registry tự bung thành
    `<alias>_line`, `<alias>_signal`, `<alias>_hist` an toàn.
    """
    n = len(candles)
    ema_fast = ema(candles, fast)
    ema_slow = ema(candles, slow)

    macd_line: List[Optional[float]] = [None] * n
    for i in range(n):
        if ema_fast[i] is not None and ema_slow[i] is not None:
            macd_line[i] = ema_fast[i] - ema_slow[i]

    signal_line: List[Optional[float]] = [None] * n
    histogram: List[Optional[float]] = [None] * n

    first_valid = next((i for i, v in enumerate(macd_line) if v is not None), None)
    if first_valid is not None:
        valid_vals = [v for v in macd_line[first_valid:] if v is not None]
        if len(valid_vals) >= signal:
            k = 2.0 / (signal + 1)
            sma = sum(valid_vals[:signal]) / signal
            idx = first_valid + signal - 1
            signal_line[idx] = sma
            prev = sma
            for offset in range(signal, len(valid_vals)):
                idx = first_valid + offset
                val = macd_line[idx]
                assert val is not None
                cur = val * k + prev * (1.0 - k)
                signal_line[idx] = cur
                prev = cur

    for i in range(n):
        if macd_line[i] is not None and signal_line[i] is not None:
            histogram[i] = macd_line[i] - signal_line[i]

    return {"line": macd_line, "signal": signal_line, "hist": histogram}
