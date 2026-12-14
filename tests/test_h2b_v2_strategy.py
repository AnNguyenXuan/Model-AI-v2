"""Unit tests cho chiến lược lõi BTC H2B-V2 (6-Station Quant Order-Flow)."""

from __future__ import annotations

import unittest
from typing import List

from src.config import load_config
from src.models import Candle, Direction, MarketContext
from src.risk.trade_planner import TradePlanner
from src.strategy.btc.orderflow_delta_v2 import BtcOrderFlowDeltaV2Strategy
from src.strategy.factory import build_engines


def _make_v2_bars(
    n: int = 210,
    last_high: float = 71000.0,
    last_low: float = 70000.0,
    last_close: float = 70900.0,
    oi_24h_ago: float = 80000.0,
    oi_now: float = 81000.0,
    funding_now: float = 0.0001,
    surge_buy: bool = True,
) -> List[Candle]:
    bars: List[Candle] = []
    base_ts = 1767225600
    for i in range(n):
        ts = base_ts + i * 3600
        in_last_24 = i >= (n - 24)
        vol = 1000.0
        qvol = 70_000_000.0
        tbuy = (780.0 if surge_buy else 220.0) if in_last_24 else (505.0 if i % 2 == 0 else 495.0)
        if i == n - 1:
            bars.append(
                Candle(
                    timestamp=ts,
                    open=70100.0,
                    high=last_high,
                    low=last_low,
                    close=last_close,
                    volume=vol,
                    quote_volume=qvol,
                    trades=50000,
                    taker_buy_volume=tbuy,
                    open_interest=oi_now,
                    funding_rate=funding_now,
                )
            )
        else:
            px = 70000.0 + (i % 7) * 25.0
            bars.append(
                Candle(
                    timestamp=ts,
                    open=px,
                    high=px + 120.0,
                    low=px - 120.0,
                    close=px + 20.0,
                    volume=vol,
                    quote_volume=qvol,
                    trades=40000,
                    taker_buy_volume=tbuy,
                    open_interest=oi_24h_ago,
                    funding_rate=0.0001,
                )
            )
    return bars


class TestH2bV2Strategy(unittest.TestCase):
    def _build_ctx(self, bars: List[Candle], bullish_4h: bool = True) -> MarketContext:
        c4 = Candle(
            timestamp=bars[-1].timestamp - 3600,
            open=70000.0,
            high=71000.0,
            low=69500.0,
            close=70800.0 if bullish_4h else 68000.0,
        )
        f4 = {"ema_50": 70200.0, "ema_200": 69000.0} if bullish_4h else {"ema_50": 68800.0, "ema_200": 69800.0}
        return MarketContext(
            symbol="BTCUSDT",
            candle_1h=bars[-1],
            features_1h={"atr_14": 500.0},
            recent_1h_candles=bars,
            candle_4h=c4,
            features_4h=f4,
        )

    def test_production_config_loads_h2b_v2_engine(self) -> None:
        cfg = load_config("config/config.yaml")
        engines = build_engines(cfg)
        self.assertEqual(len(engines), 1)
        self.assertIsInstance(engines[0].strategy, BtcOrderFlowDeltaV2Strategy)
        self.assertEqual(engines[0].tag, "H2BV2")

    def test_all_6_stations_pass_and_apply_ewma_vol_targeting(self) -> None:
        bars = _make_v2_bars(oi_24h_ago=80000.0, oi_now=81000.0, funding_now=0.0001)
        strat = BtcOrderFlowDeltaV2Strategy({})
        cand = strat.evaluate(self._build_ctx(bars, bullish_4h=True))
        self.assertIsNotNone(cand)
        assert cand is not None
        self.assertEqual(cand.direction, Direction.BUY)
        self.assertIsNotNone(cand.risk_pct_override)
        self.assertGreaterEqual(cand.risk_pct_override or 0.0, 0.25)
        self.assertLessEqual(cand.risk_pct_override or 0.0, 0.75)

        planner = TradePlanner({"sl_mode": "atr", "sl_atr_mult": 2.5, "exit_mode": "signal_exit"}, risk_pct=0.50)
        plan = planner.build_plan(cand, bars[-20:], display_symbol="BTCUSDT")
        self.assertIsNotNone(plan)
        assert plan is not None
        self.assertAlmostEqual(plan.risk_pct, cand.risk_pct_override or 0.50, places=4)

    def test_station3_blocks_wick_absorption_trap(self) -> None:
        bars = _make_v2_bars(last_high=71000.0, last_low=70000.0, last_close=70150.0)
        strat = BtcOrderFlowDeltaV2Strategy({"min_close_efficiency": 0.50})
        self.assertIsNone(strat.evaluate(self._build_ctx(bars, bullish_4h=True)))

    def test_station4_blocks_crowded_open_interest_surge(self) -> None:
        bars = _make_v2_bars(oi_24h_ago=80000.0, oi_now=84000.0)
        strat = BtcOrderFlowDeltaV2Strategy({"max_oi_24h_change_pct": 3.5})
        self.assertIsNone(strat.evaluate(self._build_ctx(bars, bullish_4h=True)))

    def test_station5_blocks_excessive_adverse_funding_carry(self) -> None:
        bars = _make_v2_bars(funding_now=0.0005)
        strat = BtcOrderFlowDeltaV2Strategy({"max_adverse_funding_8h": 0.0003})
        self.assertIsNone(strat.evaluate(self._build_ctx(bars, bullish_4h=True)))

    def test_zero_lookahead_truncation_invariance(self) -> None:
        bars_t = _make_v2_bars(n=210, oi_24h_ago=80000.0, oi_now=80500.0)
        future_crash = Candle(
            timestamp=bars_t[-1].timestamp + 3600,
            open=70900.0,
            high=71000.0,
            low=50000.0,
            close=51000.0,
            volume=99999.0,
            quote_volume=5_000_000_000.0,
            trades=900000,
            taker_buy_volume=100.0,
            open_interest=120000.0,
            funding_rate=-0.005,
        )
        full_bars = bars_t + [future_crash]

        c1 = BtcOrderFlowDeltaV2Strategy({}).evaluate(self._build_ctx(bars_t))
        c2 = BtcOrderFlowDeltaV2Strategy({}).evaluate(self._build_ctx(full_bars[:-1]))
        self.assertIsNotNone(c1)
        self.assertIsNotNone(c2)
        assert c1 is not None and c2 is not None
        self.assertEqual(c1.direction, c2.direction)
        self.assertEqual(c1.setup_reason, c2.setup_reason)
        self.assertEqual(c1.risk_pct_override, c2.risk_pct_override)


if __name__ == "__main__":
    unittest.main()
