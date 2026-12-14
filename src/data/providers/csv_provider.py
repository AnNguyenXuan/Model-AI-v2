"""Provider đọc/ghi dữ liệu lịch sử OHLCV chuẩn hóa dạng CSV phục vụ backtest dài hạn."""

from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from src.data.providers.base import MarketDataProvider
from src.models import Candle

_CSV_FIELDS = ["timestamp", "open", "high", "low", "close", "volume"]
_TS_FORMAT = "%Y-%m-%d %H:%M:%S"

_DATETIME_FORMATS = (
    "%Y.%m.%d %H:%M:%S",
    "%Y.%m.%d %H:%M",
    "%Y.%m.%d",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d",
)


_DAY_TS_CACHE: Dict[tuple[int, int, int], int] = {}


def _utc_day_ts(year: int, month: int, day: int) -> int:
    key = (year, month, day)
    ts = _DAY_TS_CACHE.get(key)
    if ts is None:
        ts = int(datetime(year, month, day, tzinfo=timezone.utc).timestamp())
        if len(_DAY_TS_CACHE) < 32768:
            _DAY_TS_CACHE[key] = ts
    return ts


def parse_timestamp(value: str) -> int:
    """
    Chấp nhận nhiều định dạng thời gian phổ biến (UTC):
    - Epoch seconds / milliseconds
    - ISO-8601 ('2025-01-01T00:00:00Z')
    - MT4/MT5/Dukascopy ('2004.06.11 07:00')
    - Chuẩn CSV ('2025-01-01 00:00:00' hoặc '2025-01-01')
    """
    s = value.strip()
    n = len(s)

    # Đường đi nhanh không sinh exception cho format ngày phổ biến (MT4/MT5/CSV chuẩn)
    if n >= 10 and s[4] in (".", "-") and s[7] == s[4]:
        try:
            yr = int(s[0:4])
            mo = int(s[5:7])
            dy = int(s[8:10])
            if n == 10:
                return _utc_day_ts(yr, mo, dy)
            if s[10] == " " and n in (16, 19) and s[13] == ":":
                hr = int(s[11:13])
                mn = int(s[14:16])
                sc = int(s[17:19]) if (n == 19 and s[16] == ":") else 0
                if n == 16 or s[16] == ":":
                    return _utc_day_ts(yr, mo, dy) + hr * 3600 + mn * 60 + sc
        except ValueError:
            pass

    if n > 0 and s[0].isdigit() and "T" not in s and " " not in s and "-" not in s and ":" not in s:
        try:
            num = int(float(s))
            return num // 1000 if num > 10**11 else num
        except ValueError:
            pass

    if "T" in s:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())

    for fmt in _DATETIME_FORMATS:
        try:
            dt = datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
            return int(dt.timestamp())
        except ValueError:
            continue

    raise ValueError(f"Không nhận diện được định dạng thời gian: '{value}'")


def save_candles_to_csv(path: str | Path, candles: List[Candle]) -> None:
    """Lưu danh sách Candle ra CSV với timestamp UTC dễ đọc."""
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=_CSV_FIELDS)
        writer.writeheader()
        for c in candles:
            ts_str = datetime.fromtimestamp(c.timestamp, tz=timezone.utc).strftime(_TS_FORMAT)
            writer.writerow(
                {
                    "timestamp": ts_str,
                    "open": f"{c.open:.4f}",
                    "high": f"{c.high:.4f}",
                    "low": f"{c.low:.4f}",
                    "close": f"{c.close:.4f}",
                    "volume": f"{c.volume:.4f}",
                }
            )


class CsvDataProvider(MarketDataProvider):
    """
    Đọc dữ liệu OHLCV từ file CSV theo từng timeframe đã cấu hình.
    Tự động nhận diện dấu phân cách (',' hoặc ';') và tên cột không phân biệt hoa thường
    (Date/timestamp, Open/open, High/high, Low/low, Close/close, Volume/volume).
    """

    def __init__(self, paths_by_timeframe: Dict[str, str]):
        self.paths_by_timeframe = paths_by_timeframe

    def fetch_candles(
        self,
        symbol: str,
        timeframe: str,
        limit: Optional[int] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> List[Candle]:
        csv_path_str = self.paths_by_timeframe.get(timeframe, "").strip()
        if not csv_path_str:
            raise FileNotFoundError(
                f"Chưa cấu hình đường dẫn CSV cho timeframe '{timeframe}'."
            )

        path = Path(csv_path_str)
        if not path.exists():
            raise FileNotFoundError(f"Không tìm thấy file dữ liệu lịch sử: {path}")

        start_ts = parse_timestamp(start_date) if start_date else None
        end_ts = None
        if end_date:
            end_str = f"{end_date} 23:59:59" if len(end_date.strip()) == 10 else end_date
            end_ts = parse_timestamp(end_str)

        candles: List[Candle] = []
        with open(path, "r", newline="", encoding="utf-8-sig") as f:
            header_line = f.readline()
            if not header_line:
                return []
            delimiter = ";" if header_line.count(";") > header_line.count(",") else ","
            f.seek(0)

            reader = csv.reader(f, delimiter=delimiter)
            try:
                fieldnames = next(reader)
            except StopIteration:
                return []
            if not fieldnames:
                return []

            # Ánh xạ tên cột không phân biệt chữ hoa/thường sang chỉ số cột
            col_idx = {name.strip().lower(): idx for idx, name in enumerate(fieldnames)}
            ts_idx = (
                col_idx.get("timestamp")
                if "timestamp" in col_idx
                else col_idx.get("datetime")
                if "datetime" in col_idx
                else col_idx.get("date")
                if "date" in col_idx
                else col_idx.get("time")
            )
            o_idx = col_idx.get("open")
            h_idx = col_idx.get("high")
            l_idx = col_idx.get("low")
            c_idx = col_idx.get("close")
            v_idx = col_idx.get("volume") if "volume" in col_idx else col_idx.get("tick_volume")
            qv_idx = col_idx.get("quote_volume")
            tr_idx = col_idx.get("trades")
            tb_idx = col_idx.get("taker_buy_volume")
            tbq_idx = col_idx.get("taker_buy_quote_volume")
            oi_idx = col_idx.get("open_interest")
            fr_idx = (
                col_idx.get("latest_funding_rate")
                if "latest_funding_rate" in col_idx
                else col_idx.get("funding_rate")
            )

            if any(idx is None for idx in (ts_idx, o_idx, h_idx, l_idx, c_idx)):
                raise ValueError(
                    f"File CSV {path} thiếu cột OHLC/Date bắt buộc. Các cột hiện có: {fieldnames}"
                )

            assert ts_idx is not None and o_idx is not None and h_idx is not None and l_idx is not None and c_idx is not None
            min_cols = max(ts_idx, o_idx, h_idx, l_idx, c_idx) + 1
            for row in reader:
                if len(row) < min_cols:
                    continue
                ts_raw = row[ts_idx]
                if not ts_raw:
                    continue
                ts = parse_timestamp(ts_raw)
                if start_ts is not None and ts < start_ts:
                    continue
                if end_ts is not None and ts > end_ts:
                    continue
                vol = float(row[v_idx]) if (v_idx is not None and v_idx < len(row) and row[v_idx]) else 0.0
                qvol = float(row[qv_idx]) if (qv_idx is not None and qv_idx < len(row) and row[qv_idx]) else 0.0
                trds = int(float(row[tr_idx])) if (tr_idx is not None and tr_idx < len(row) and row[tr_idx]) else 0
                tbuy = float(row[tb_idx]) if (tb_idx is not None and tb_idx < len(row) and row[tb_idx]) else 0.0
                tbq = float(row[tbq_idx]) if (tbq_idx is not None and tbq_idx < len(row) and row[tbq_idx]) else 0.0
                oi_v = float(row[oi_idx]) if (oi_idx is not None and oi_idx < len(row) and row[oi_idx]) else 0.0
                fr_v = float(row[fr_idx]) if (fr_idx is not None and fr_idx < len(row) and row[fr_idx]) else 0.0
                candles.append(
                    Candle(
                        timestamp=ts,
                        open=float(row[o_idx]),
                        high=float(row[h_idx]),
                        low=float(row[l_idx]),
                        close=float(row[c_idx]),
                        volume=vol,
                        quote_volume=qvol,
                        trades=trds,
                        taker_buy_volume=tbuy,
                        taker_buy_quote_volume=tbq,
                        open_interest=oi_v,
                        funding_rate=fr_v,
                    )
                )

        candles.sort(key=lambda c: c.timestamp)
        # Chỉ cắt theo limit nếu người dùng yêu cầu rõ (không bao giờ âm thầm cắt khi backtest dài hạn)
        if limit is not None and limit > 0 and len(candles) > limit:
            candles = candles[-limit:]
        return candles
