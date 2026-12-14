"""
Tiền xử lý dữ liệu OHLCV & Order-Flow 24/7 UTC cho Crypto (Binance USDT-M Futures),
kiểm tra chất lượng chuỗi thời gian, lọc nến chưa đóng (chống repaint) và đồng bộ
đa khung thời gian (Multi-Timeframe Alignment) tuyệt đối KHÔNG lookahead bias.
"""

from __future__ import annotations

import time
from typing import Dict, List, Optional, Tuple

from src.models import Candle

TIMEFRAME_SECONDS: Dict[str, int] = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "4h": 14400,
    "1d": 86400,
}


def timeframe_to_seconds(timeframe: str) -> int:
    sec = TIMEFRAME_SECONDS.get(timeframe)
    if sec is None:
        raise ValueError(f"Timeframe không hợp lệ: '{timeframe}'")
    return sec


def clean_candles(candles: List[Candle]) -> List[Candle]:
    """
    Khử trùng theo timestamp, loại bỏ nến lỗi giá (close <= 0 hoặc high < low)
    và sắp xếp tăng dần theo thời gian.
    """
    valid: Dict[int, Candle] = {}
    for c in candles:
        if c.close <= 0 or c.open <= 0 or c.high <= 0 or c.low <= 0:
            continue
        if c.high < c.low or c.high < max(c.open, c.close) or c.low > min(c.open, c.close):
            continue
        valid[c.timestamp] = c
    return sorted(valid.values(), key=lambda c: c.timestamp)


def drop_unclosed_candles(
    candles: List[Candle],
    timeframe: str,
    now_ts: Optional[int] = None,
) -> List[Candle]:
    """
    Loại bỏ nến đang chạy chưa đóng cửa để chống repaint khi chạy realtime.
    Một nến mở lúc `c.timestamp` có độ dài `tf_sec` CHỈ được coi là đã đóng khi:
        c.timestamp + tf_sec <= now_ts
    """
    tf_sec = timeframe_to_seconds(timeframe)
    ref_ts = int(time.time()) if now_ts is None else now_ts
    return [c for c in candles if c.timestamp + tf_sec <= ref_ts]


def validate_no_gaps(
    candles: List[Candle],
    timeframe: str,
) -> List[Tuple[int, int]]:
    """Kiểm tra khoảng trống dữ liệu bất thường trên thị trường Crypto 24/7 UTC."""
    tf_sec = timeframe_to_seconds(timeframe)
    gaps: List[Tuple[int, int]] = []
    for prev, cur in zip(candles, candles[1:]):
        if cur.timestamp - prev.timestamp != tf_sec:
            gaps.append((prev.timestamp, cur.timestamp))
    return gaps


def resample_candles(candles: List[Candle], target_tf: str) -> List[Candle]:
    """
    Tổng hợp nến khung lớn hơn (vd 5m/15m/30m -> 1h/4h, hoặc 1h -> 4h/1d) theo đúng bucket UTC.
    Bảo toàn đầy đủ tổng khối lượng/order-flow và trạng thái Open Interest / Funding cuối kỳ.
    """
    target_sec = timeframe_to_seconds(target_tf)
    if target_sec < 300:
        raise ValueError(f"Khung thời gian đích không hợp lệ để resample: {target_tf}")

    buckets: Dict[int, List[Candle]] = {}
    for c in candles:
        bucket_ts = (c.timestamp // target_sec) * target_sec
        buckets.setdefault(bucket_ts, []).append(c)

    result: List[Candle] = []
    for bucket_ts in sorted(buckets.keys()):
        group = sorted(buckets[bucket_ts], key=lambda x: x.timestamp)
        result.append(
            Candle(
                timestamp=bucket_ts,
                open=group[0].open,
                high=max(x.high for x in group),
                low=min(x.low for x in group),
                close=group[-1].close,
                volume=sum(x.volume for x in group),
                quote_volume=sum(x.quote_volume for x in group),
                trades=sum(x.trades for x in group),
                taker_buy_volume=sum(x.taker_buy_volume for x in group),
                taker_buy_quote_volume=sum(x.taker_buy_quote_volume for x in group),
                open_interest=group[-1].open_interest,
                funding_rate=group[-1].funding_rate,
            )
        )
    return result


def align_higher_timeframe(
    base_candles: List[Candle],
    base_tf: str,
    htf_candles: List[Candle],
    htf_tf: str,
) -> List[Optional[int]]:
    """
    Ánh xạ mỗi nến khung nhỏ `base_candles[i]` sang chỉ số `j` của nến khung lớn
    `htf_candles[j]` ĐÃ ĐÓNG CỬA gần nhất tại thời điểm `base_candles[i]` đóng cửa:
        htf_candles[j].timestamp + htf_sec <= base_candles[i].timestamp + base_sec
    """
    base_sec = timeframe_to_seconds(base_tf)
    htf_sec = timeframe_to_seconds(htf_tf)

    aligned: List[Optional[int]] = [None] * len(base_candles)
    if not base_candles or not htf_candles:
        return aligned

    j = -1
    n_htf = len(htf_candles)
    for i, base_c in enumerate(base_candles):
        base_close_ts = base_c.timestamp + base_sec
        while j + 1 < n_htf and (htf_candles[j + 1].timestamp + htf_sec) <= base_close_ts:
            j += 1
        aligned[i] = j if j >= 0 else None

    return aligned
