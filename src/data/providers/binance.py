"""
Provider lấy dữ liệu Crypto 24/7 từ Binance Public REST API (nâng cấp cho H2B-V2):
- Không yêu cầu API Key cho toàn bộ dữ liệu công khai.
- Khi `market_type="futures"` và `enrich_derivatives=True`, tự động lấy và căn chỉnh NHÂN QUẢ
  cả 3 luồng dữ liệu phái sinh trên từng cây nến:
  1. `/fapi/v1/klines`: OHLC, Volume, QuoteVolume (USD), Trades, TakerBuyVolume.
  2. `/futures/data/openInterestHist`: Lượng hợp đồng mở (Open Interest) phục vụ Trạm 4 (`OI_24h < +3.5%`).
  3. `/fapi/v1/fundingRate`: Phí Funding 8H đã chốt phục vụ Trạm 5 (`Funding Carry <= +3 bps`).
- Hỗ trợ `/fapi/v1/ticker/price` để ghi nhận kiểm toán trượt giá thật lúc phát tín hiệu.
"""

from __future__ import annotations

import bisect
import logging
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

import requests

from src.data.pipeline import clean_candles, timeframe_to_seconds
from src.data.providers.base import MarketDataProvider
from src.models import Candle

logger = logging.getLogger("h2b_v2_bot.data.binance")

_VALID_INTERVALS = {"1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d"}
_OI_PERIODS = {"5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d"}
_MAX_LIMIT = 1000


class BinanceAPIError(RuntimeError):
    """Lỗi khi gọi Binance Public REST API."""


class BinanceProvider(MarketDataProvider):
    def __init__(
        self,
        base_url: Optional[str] = None,
        market_type: str = "futures",  # futures | spot
        enrich_derivatives: bool = True,
        timeout_sec: int = 15,
        max_retries: int = 3,
        retry_backoff_sec: float = 1.5,
    ):
        self.market_type = market_type.lower()
        if base_url:
            self.base_url = base_url.rstrip("/")
        elif self.market_type == "futures":
            self.base_url = "https://fapi.binance.com"
        else:
            self.base_url = "https://api.binance.com"
        self.enrich_derivatives = bool(enrich_derivatives) and (self.market_type == "futures")
        self.timeout_sec = timeout_sec
        self.max_retries = max_retries
        self.retry_backoff_sec = retry_backoff_sec

    @property
    def _klines_url(self) -> str:
        path = "/fapi/v1/klines" if self.market_type == "futures" else "/api/v3/klines"
        return f"{self.base_url}{path}"

    @property
    def _ticker_url(self) -> str:
        path = "/fapi/v1/ticker/price" if self.market_type == "futures" else "/api/v3/ticker/price"
        return f"{self.base_url}{path}"

    @property
    def _oi_hist_url(self) -> str:
        return f"{self.base_url}/futures/data/openInterestHist"

    @property
    def _funding_url(self) -> str:
        return f"{self.base_url}/fapi/v1/fundingRate"

    def fetch_live_price(self, symbol: str) -> Optional[float]:
        """Lấy giá thị trường tức thời từ Binance Public Ticker API để đo trượt giá thật."""
        try:
            resp = requests.get(
                self._ticker_url,
                params={"symbol": symbol.upper()},
                timeout=min(self.timeout_sec, 5),
            )
            resp.raise_for_status()
            data = resp.json()
            return float(data["price"])
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            logger.warning("Không lấy được giá thị trường tức thời Binance (%s): %s", symbol, exc)
            return None

    def fetch_candles(
        self,
        symbol: str,
        timeframe: str,
        limit: int = 300,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> List[Candle]:
        if timeframe not in _VALID_INTERVALS:
            raise ValueError(f"Timeframe '{timeframe}' không hợp lệ với Binance: {sorted(_VALID_INTERVALS)}")

        tf_sec = timeframe_to_seconds(timeframe)
        tf_ms = tf_sec * 1000
        sym = symbol.replace("/", "").upper()

        if start_date is not None:
            start_ms = self._parse_date_ms(start_date, end_of_day=False)
            end_ms = self._parse_date_ms(end_date, end_of_day=True) if end_date else int(time.time() * 1000)
            candles = self._fetch_range_forward(sym, timeframe, start_ms, end_ms, tf_ms)
        else:
            all_candles: List[Candle] = []
            remaining = limit
            end_ms_opt: Optional[int] = self._parse_date_ms(end_date, end_of_day=True) if end_date else None
            while remaining > 0:
                batch_lim = min(remaining, _MAX_LIMIT)
                batch = self._request_klines(sym, timeframe, batch_lim, start_ms=None, end_ms=end_ms_opt)
                if not batch:
                    break
                all_candles = batch + all_candles
                remaining -= len(batch)
                if len(batch) < batch_lim:
                    break
                end_ms_opt = batch[0].timestamp * 1000 - 1
                time.sleep(0.08)
            ordered = clean_candles(all_candles)
            candles = ordered[-limit:] if len(ordered) > limit else ordered

        # Bổ sung nhân quả Open Interest & Funding Rate cho khung entry Futures (vd 1h / 30m / 15m / 5m)
        if self.enrich_derivatives and candles and timeframe in _OI_PERIODS and tf_sec <= 3600:
            candles = self._attach_derivatives_state(sym, timeframe, tf_sec, candles)

        return candles

    def _attach_derivatives_state(
        self,
        symbol: str,
        timeframe: str,
        tf_sec: int,
        candles: List[Candle],
    ) -> List[Candle]:
        """
        Gắn `open_interest` và `funding_rate` nhân quả vào từng nến:
        Nến mở tại `ts` đóng tại `close_ts = ts + tf_sec` -> chỉ nhận dữ liệu đã chốt `<= close_ts`.
        """
        start_ms = candles[0].timestamp * 1000
        end_ms = (candles[-1].timestamp + tf_sec) * 1000

        oi_pairs = self._fetch_open_interest_series(symbol, timeframe, len(candles), start_ms, end_ms)
        fund_pairs = self._fetch_funding_series(symbol, start_ms - 8 * 3600 * 1000, end_ms)

        if not oi_pairs and not fund_pairs:
            return candles

        oi_ts = [p[0] for p in oi_pairs]
        fund_ts = [p[0] for p in fund_pairs]

        enriched: List[Candle] = []
        for c in candles:
            close_ts = c.timestamp + tf_sec
            oi_val = c.open_interest
            if oi_ts:
                idx_oi = bisect.bisect_right(oi_ts, close_ts) - 1
                if idx_oi >= 0 and (close_ts - oi_ts[idx_oi]) <= 2 * tf_sec:
                    oi_val = oi_pairs[idx_oi][1]

            fund_val = c.funding_rate
            if fund_ts:
                idx_f = bisect.bisect_right(fund_ts, close_ts) - 1
                if idx_f >= 0:
                    fund_val = fund_pairs[idx_f][1]

            enriched.append(
                Candle(
                    timestamp=c.timestamp,
                    open=c.open,
                    high=c.high,
                    low=c.low,
                    close=c.close,
                    volume=c.volume,
                    quote_volume=c.quote_volume,
                    trades=c.trades,
                    taker_buy_volume=c.taker_buy_volume,
                    taker_buy_quote_volume=c.taker_buy_quote_volume,
                    open_interest=oi_val,
                    funding_rate=fund_val,
                )
            )
        return enriched

    def _fetch_open_interest_series(
        self,
        symbol: str,
        period: str,
        candle_count: int,
        start_ms: int,
        end_ms: int,
    ) -> List[Tuple[int, float]]:
        """Lấy chuỗi Open Interest từ `/futures/data/openInterestHist` (tối đa 500 bản ghi/lần)."""
        try:
            lim = min(500, max(candle_count + 10, 60))
            params: Dict[str, object] = {"symbol": symbol, "period": period, "limit": lim}
            # Nếu cửa sổ nằm trong 29 ngày gần nhất thì truyền endTime để khớp chính xác
            if int(time.time() * 1000) - start_ms <= 29 * 86400 * 1000:
                params["endTime"] = end_ms
            resp = requests.get(self._oi_hist_url, params=params, timeout=self.timeout_sec)
            if resp.status_code != 200:
                logger.warning("Binance openInterestHist trả mã %d: %s", resp.status_code, resp.text[:160])
                return []
            rows = resp.json()
            by_ts: Dict[int, float] = {}
            for r in rows:
                ts_sec = int(r["timestamp"]) // 1000
                by_ts[ts_sec] = float(r["sumOpenInterest"])
            return [(k, by_ts[k]) for k in sorted(by_ts)]
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            logger.warning("Không lấy được Open Interest Binance (%s): %s", symbol, exc)
            return []

    def _fetch_funding_series(
        self,
        symbol: str,
        start_ms: int,
        end_ms: int,
    ) -> List[Tuple[int, float]]:
        """Lấy lịch sử Funding Rate 8H đã chốt từ `/fapi/v1/fundingRate`."""
        try:
            params: Dict[str, object] = {
                "symbol": symbol,
                "startTime": max(0, start_ms),
                "endTime": end_ms,
                "limit": 1000,
            }
            resp = requests.get(self._funding_url, params=params, timeout=self.timeout_sec)
            if resp.status_code != 200:
                logger.warning("Binance fundingRate trả mã %d: %s", resp.status_code, resp.text[:160])
                return []
            rows = resp.json()
            by_ts: Dict[int, float] = {}
            for r in rows:
                # Làm tròn về giây nguyên để khớp chuẩn mốc 00:00 / 08:00 / 16:00 UTC
                ts_sec = (int(r["fundingTime"]) + 500) // 1000
                by_ts[ts_sec] = float(r["fundingRate"])
            return [(k, by_ts[k]) for k in sorted(by_ts)]
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            logger.warning("Không lấy được Funding Rate Binance (%s): %s", symbol, exc)
            return []

    def _fetch_range_forward(
        self, symbol: str, timeframe: str, start_ms: int, end_ms: int, tf_ms: int
    ) -> List[Candle]:
        all_candles: List[Candle] = []
        cur_start = start_ms
        while cur_start <= end_ms:
            batch = self._request_klines(symbol, timeframe, _MAX_LIMIT, start_ms=cur_start, end_ms=end_ms)
            if not batch:
                break
            all_candles.extend(batch)
            last_open_ms = batch[-1].timestamp * 1000
            if len(batch) < _MAX_LIMIT or last_open_ms + tf_ms > end_ms:
                break
            cur_start = last_open_ms + tf_ms
            time.sleep(0.08)
        return clean_candles(all_candles)

    def _request_klines(
        self,
        symbol: str,
        timeframe: str,
        limit: int,
        start_ms: Optional[int],
        end_ms: Optional[int],
    ) -> List[Candle]:
        params: Dict[str, object] = {"symbol": symbol, "interval": timeframe, "limit": limit}
        if start_ms is not None:
            params["startTime"] = start_ms
        if end_ms is not None:
            params["endTime"] = end_ms

        last_err: Optional[Exception] = None
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = requests.get(self._klines_url, params=params, timeout=self.timeout_sec)
                if resp.status_code == 429 and attempt < self.max_retries:
                    wait = self.retry_backoff_sec * (2 ** attempt)
                    logger.warning("Binance rate-limit (429), chờ %.1fs...", wait)
                    time.sleep(wait)
                    continue
                resp.raise_for_status()
                rows = resp.json()
                return [
                    Candle(
                        timestamp=int(r[0] // 1000),
                        open=float(r[1]),
                        high=float(r[2]),
                        low=float(r[3]),
                        close=float(r[4]),
                        volume=float(r[5]),
                        quote_volume=float(r[7]) if len(r) > 7 else 0.0,
                        trades=int(r[8]) if len(r) > 8 else 0,
                        taker_buy_volume=float(r[9]) if len(r) > 9 else 0.0,
                        taker_buy_quote_volume=float(r[10]) if len(r) > 10 else 0.0,
                    )
                    for r in rows
                ]
            except (requests.RequestException, ValueError) as exc:
                last_err = exc
                if attempt < self.max_retries:
                    wait = self.retry_backoff_sec * (2 ** (attempt - 1))
                    logger.warning("Lỗi mạng Binance (%d/%d): %s — thử lại sau %.1fs", attempt, self.max_retries, exc, wait)
                    time.sleep(wait)

        raise BinanceAPIError(f"Gọi Binance API thất bại sau {self.max_retries} lần: {last_err}")

    @staticmethod
    def _parse_date_ms(value: str, end_of_day: bool = False) -> int:
        s = value.strip()
        if len(s) == 10:
            s = f"{s} 23:59:59" if end_of_day else f"{s} 00:00:00"
        dt = datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
