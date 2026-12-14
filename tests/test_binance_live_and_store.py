"""Unit & Integration tests cho BinanceProvider Live (Klines + OI + Funding), StateStore, LiveRunner & Telegram."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import List, Optional
from unittest.mock import MagicMock, patch

from src.config import load_config
from src.data.providers.base import MarketDataProvider
from src.data.providers.binance import BinanceProvider
from src.models import Candle
from src.notifier.telegram import TelegramNotifier
from src.runner.live_runner import LiveRunner
from src.storage.state_store import StateStore
from src.strategy.factory import build_engines
from tests.test_h2b_v2_strategy import _make_v2_bars


class _FakeProvider(MarketDataProvider):
    def __init__(self, bars_1h: List[Candle]):
        self.bars_1h = bars_1h

    def fetch_candles(
        self,
        symbol: str,
        timeframe: str,
        limit: int = 300,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> List[Candle]:
        if timeframe == "1h":
            return self.bars_1h
        # Tạo chuỗi 4H & 1D tăng sạch phục vụ LiveRunner
        step = 14400 if timeframe == "4h" else 86400
        start_ts = self.bars_1h[0].timestamp - 260 * step
        return [
            Candle(
                timestamp=start_ts + i * step,
                open=60000.0 + i * 30.0,
                high=60100.0 + i * 30.0,
                low=59900.0 + i * 30.0,
                close=60050.0 + i * 30.0,
                volume=1000.0,
            )
            for i in range(260)
        ]

    def fetch_live_price(self, symbol: str) -> Optional[float]:
        return 70925.0


class TestBinanceLiveAndStore(unittest.TestCase):
    @patch("src.data.providers.binance.requests.get")
    def test_binance_provider_causally_attaches_oi_and_funding(self, mock_get: MagicMock) -> None:
        # Nến 1H mở lúc 07:00 (25200) -> đóng lúc 08:00 (28800); nến 08:00 (28800) -> đóng lúc 09:00 (32400)
        klines_json = [
            [25200 * 1000, "70000", "70500", "69900", "70400", "1000", 28799999, "70000000", 40000, "650", "45500000", "0"],
            [28800 * 1000, "70400", "70800", "70300", "70700", "1200", 32399999, "84000000", 45000, "800", "56000000", "0"],
        ]
        # OI công bố lúc 08:00 (28800), 09:00 (32400) và một bản ghi tương lai 10:00 (36000)
        oi_json = [
            {"symbol": "BTCUSDT", "sumOpenInterest": "81000.5", "timestamp": 28800 * 1000},
            {"symbol": "BTCUSDT", "sumOpenInterest": "82500.0", "timestamp": 32400 * 1000},
            {"symbol": "BTCUSDT", "sumOpenInterest": "99999.0", "timestamp": 36000 * 1000},
        ]
        # Funding chốt lúc 00:00 (0) là 0.0001, lúc 08:00 (28800) là 0.00025, tương lai 16:00 (57600) là 0.009
        fund_json = [
            {"symbol": "BTCUSDT", "fundingTime": 0, "fundingRate": "0.00010"},
            {"symbol": "BTCUSDT", "fundingTime": 28800 * 1000, "fundingRate": "0.00025"},
            {"symbol": "BTCUSDT", "fundingTime": 57600 * 1000, "fundingRate": "0.00900"},
        ]

        def _side_effect(url: str, **kwargs):
            resp = MagicMock()
            resp.status_code = 200
            resp.raise_for_status.return_value = None
            if "klines" in url:
                resp.json.return_value = klines_json
            elif "openInterestHist" in url:
                resp.json.return_value = oi_json
            elif "fundingRate" in url:
                resp.json.return_value = fund_json
            return resp

        mock_get.side_effect = _side_effect
        prov = BinanceProvider(market_type="futures", enrich_derivatives=True)
        candles = prov.fetch_candles("BTCUSDT", "1h", limit=2)

        self.assertEqual(len(candles), 2)
        # Nến 07:00 đóng lúc 08:00 (28800) -> nhận đúng OI tại 28800 (81000.5) & Funding 08:00 (0.00025)
        self.assertAlmostEqual(candles[0].open_interest, 81000.5)
        self.assertAlmostEqual(candles[0].funding_rate, 0.00025)
        # Nến 08:00 đóng lúc 09:00 (32400) -> nhận đúng OI tại 32400 (82500.0), tuyệt đối KHÔNG nhìn OI 10:00 (99999.0)
        self.assertAlmostEqual(candles[1].open_interest, 82500.0)
        self.assertAlmostEqual(candles[1].funding_rate, 0.00025)

    def test_live_runner_end_to_end_idempotency_and_slippage_log(self) -> None:
        cfg = load_config("config/config.yaml")
        bars_1h = _make_v2_bars(n=220, oi_24h_ago=80000.0, oi_now=81000.0, funding_now=0.0001)
        now_after_close = bars_1h[-1].timestamp + 3615

        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            cfg["live"]["slippage_log_path"] = str(tmp_p / "slippage.csv")
            store = StateStore(db_path=str(tmp_p / "state.db"))
            notifier = TelegramNotifier(enabled=False, bot_title="BTC H2B-V2 BOT")
            engines = build_engines(cfg)
            runner = LiveRunner(
                cfg=cfg,
                provider=_FakeProvider(bars_1h),
                engines=engines,
                store=store,
                notifier=notifier,
            )

            r1 = runner.run_once(now_ts=now_after_close)
            self.assertEqual(r1["status"], "ok")
            self.assertEqual(len(r1["new_signal_ids"]), 1)
            self.assertTrue((tmp_p / "slippage.csv").exists())

            open_signals = store.get_open_signals()
            self.assertEqual(len(open_signals), 1)
            msg_html = notifier.format_signal_message(open_signals[0], market_price=70925.0)
            self.assertIn("H2B-V2 QUANT", msg_html)
            self.assertIn("trượt", msg_html)

            # Chạy lại trên cùng cây nến -> phải báo already_processed, không gửi trùng!
            r2 = runner.run_once(now_ts=now_after_close + 10)
            self.assertEqual(r2["status"], "already_processed")
            self.assertEqual(len(store.get_open_signals()), 1)


if __name__ == "__main__":
    unittest.main()
