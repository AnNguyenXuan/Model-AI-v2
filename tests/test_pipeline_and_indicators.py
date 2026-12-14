"""Unit tests cho pipeline chuỗi thời gian 24/7 UTC và bộ chỉ báo kỹ thuật nhân quả."""

from __future__ import annotations

import unittest

from src.data.pipeline import (
    align_higher_timeframe,
    clean_candles,
    drop_unclosed_candles,
    resample_candles,
    validate_no_gaps,
)
from src.features.indicators import adx, atr, ema, rsi
from src.features.registry import build_features
from src.models import Candle


class TestPipelineAndIndicators(unittest.TestCase):
    def test_clean_candles_dedups_sorts_and_drops_corrupt(self) -> None:
        raw = [
            Candle(7200, 100, 110, 95, 105, 10),
            Candle(3600, 100, 108, 99, 104, 12),
            Candle(3600, 100, 109, 98, 106, 15),  # trùng ts -> bản sau ghi đè
            Candle(10800, 100, 90, 95, 92, 10),   # high < low -> lỗi giá
        ]
        cleaned = clean_candles(raw)
        self.assertEqual([c.timestamp for c in cleaned], [3600, 7200])
        self.assertEqual(cleaned[0].close, 106.0)

    def test_drop_unclosed_candles_prevents_repaint(self) -> None:
        bars = [
            Candle(3600, 100, 105, 98, 102),
            Candle(7200, 102, 106, 101, 104),  # đóng tại 10800
        ]
        closed = drop_unclosed_candles(bars, "1h", now_ts=10799)
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0].timestamp, 3600)

    def test_resample_preserves_orderflow_and_latest_oi_funding(self) -> None:
        bars = [
            Candle(0, 100, 110, 95, 105, volume=10, quote_volume=1000, trades=5, taker_buy_volume=6, open_interest=500, funding_rate=0.0001),
            Candle(3600, 105, 120, 100, 115, volume=20, quote_volume=2200, trades=8, taker_buy_volume=12, open_interest=520, funding_rate=0.0002),
            Candle(7200, 115, 118, 90, 95, volume=15, quote_volume=1500, trades=6, taker_buy_volume=5, open_interest=515, funding_rate=0.0002),
            Candle(10800, 95, 105, 92, 102, volume=12, quote_volume=1200, trades=4, taker_buy_volume=7, open_interest=530, funding_rate=0.0003),
        ]
        c4h = resample_candles(bars, "4h")
        self.assertEqual(len(c4h), 1)
        b = c4h[0]
        self.assertEqual((b.open, b.high, b.low, b.close), (100, 120, 90, 102))
        self.assertEqual(b.volume, 57)
        self.assertEqual(b.quote_volume, 5900)
        self.assertEqual(b.taker_buy_volume, 30)
        self.assertEqual(b.open_interest, 530)
        self.assertAlmostEqual(b.funding_rate, 0.0003)

    def test_net_taker_usd_delta_exact_and_fallback(self) -> None:
        exact = Candle(0, 100, 110, 95, 105, volume=10, quote_volume=1000, taker_buy_volume=6, taker_buy_quote_volume=620)
        self.assertAlmostEqual(exact.net_taker_usd_delta, 240.0)
        fallback = Candle(0, 100, 110, 95, 105, volume=10, quote_volume=1000, taker_buy_volume=6)
        self.assertAlmostEqual(fallback.net_taker_usd_delta, 200.0)

    def test_align_higher_timeframe_has_zero_lookahead(self) -> None:
        c1h = [Candle(i * 3600, 100, 101, 99, 100) for i in range(8)]
        c4h = resample_candles(c1h, "4h")  # ts=0 (đóng 14400) và ts=14400 (đóng 28800)
        aligned = align_higher_timeframe(c1h, "1h", c4h, "4h")
        # Nến 1h i=0,1,2 đóng tại 3600,7200,10800 < 14400 -> chưa có nến 4H nào đóng!
        self.assertEqual(aligned[:3], [None, None, None])
        # Nến 1h i=3..6 đóng tại 14400..25200 -> chỉ nhìn thấy c4h[0]
        self.assertEqual(aligned[3:7], [0, 0, 0, 0])
        # Nến 1h i=7 đóng tại 28800 -> mới nhìn thấy c4h[1]
        self.assertEqual(aligned[7], 1)

    def test_validate_no_gaps_detects_missing_bar(self) -> None:
        bars = [Candle(0, 10, 11, 9, 10), Candle(7200, 10, 11, 9, 10)]
        self.assertEqual(len(validate_no_gaps(bars, "1h")), 1)

    def test_indicators_and_registry(self) -> None:
        bars = [Candle(i * 3600, 100 + i, 102 + i, 99 + i, 101 + i) for i in range(40)]
        self.assertAlmostEqual(atr(bars, 14)[-1] or 0.0, 3.0, places=4)
        self.assertEqual(rsi(bars, 14)[-1], 100.0)
        self.assertGreater(adx(bars, 14)[-1] or 0.0, 50.0)
        self.assertIsNotNone(ema(bars, 10)[-1])
        feats = build_features(bars, {"m": {"func": "macd", "fast": 12, "slow": 26, "signal": 9}})
        self.assertIn("m_line", feats)
        self.assertIn("m_hist", feats)


if __name__ == "__main__":
    unittest.main()
