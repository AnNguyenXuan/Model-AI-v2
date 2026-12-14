"""
Tải trọn bộ dữ liệu lịch sử 7 năm (2020-01-01 -> hiện tại) từ Binance USDT-M Futures
cho chiến lược BTC H2B-V2 (6-Station Quant Order-Flow):
1. Chuỗi nến 1H & Order-Flow (`quote_volume`, `trades`, `taker_buy_volume`) từ Binance Data Vision + REST.
2. Chuỗi Funding Rate 8H thật (`data/history/BTCUSDT_funding.csv`) từ `/fapi/v1/fundingRate`.
3. Chuỗi Open Interest & Vị thế Trader lịch sử (từ 2021-12-01) từ Binance Data Vision `daily/metrics`.
4. Căn chỉnh NHÂN QUẢ (zero-lookahead) tại thời điểm đóng nến 1H và xuất ra:
   - `data/history/BTCUSDT_futures_1h_2020_2026_v2.csv`
   - `data/history/BTCUSDT_futures_1h_sealed_v2.csv` (từ 2025-11-01 trở đi)
"""

from __future__ import annotations

import argparse
import bisect
import csv
import io
import sys
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Tuple

import requests

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TLS = threading.local()


def _session() -> requests.Session:
    s = getattr(_TLS, "session", None)
    if s is None:
        s = requests.Session()
        _TLS.session = s
    return s


def _norm_ts_sec(raw_ts: int) -> int:
    if raw_ts > 10**14:
        return raw_ts // 1_000_000
    if raw_ts > 10**11:
        return raw_ts // 1_000
    return raw_ts


def _fetch_kline_month(symbol: str, year: int, month: int) -> List[Tuple]:
    url = (
        f"https://data.binance.vision/data/futures/um/monthly/klines/"
        f"{symbol}/1h/{symbol}-1h-{year:04d}-{month:02d}.zip"
    )
    for attempt in range(3):
        try:
            resp = _session().get(url, timeout=30)
            if resp.status_code in (404, 403):
                return []
            resp.raise_for_status()
            rows: List[Tuple] = []
            with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
                for name in zf.namelist():
                    if not name.endswith(".csv"):
                        continue
                    with zf.open(name) as raw_f:
                        for r in csv.reader(io.TextIOWrapper(raw_f, encoding="utf-8")):
                            if not r or not r[0][0].isdigit():
                                continue
                            rows.append(
                                (
                                    _norm_ts_sec(int(r[0])),
                                    float(r[1]),
                                    float(r[2]),
                                    float(r[3]),
                                    float(r[4]),
                                    float(r[5]),
                                    float(r[7]),
                                    int(r[8]),
                                    float(r[9]),
                                    float(r[10]),
                                )
                            )
            return rows
        except Exception:
            if attempt == 2:
                return []
            time.sleep(0.4 * (attempt + 1))
    return []


def _fetch_rest_klines_1h(symbol: str, start_ts: int, end_ts: int) -> List[Tuple]:
    cur_ms = start_ts * 1000
    end_ms = end_ts * 1000
    out: List[Tuple] = []
    sess = _session()
    while cur_ms <= end_ms:
        resp = sess.get(
            "https://fapi.binance.com/fapi/v1/klines",
            params={"symbol": symbol, "interval": "1h", "startTime": cur_ms, "endTime": end_ms, "limit": 1500},
            timeout=20,
        )
        resp.raise_for_status()
        batch = resp.json()
        if not batch:
            break
        for r in batch:
            ts = int(r[0]) // 1000
            if start_ts <= ts <= end_ts:
                out.append(
                    (ts, float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]), float(r[7]), int(r[8]), float(r[9]), float(r[10]))
                )
        last_ts = int(batch[-1][0]) // 1000
        if len(batch) < 1500 or last_ts + 3600 > end_ts:
            break
        cur_ms = (last_ts + 3600) * 1000
        time.sleep(0.06)
    return out


def _fetch_funding_all(symbol: str, start_ts: int, end_ts: int) -> Dict[int, float]:
    cur_ms = start_ts * 1000
    end_ms = end_ts * 1000
    fmap: Dict[int, float] = {}
    sess = _session()
    while cur_ms <= end_ms:
        resp = sess.get(
            "https://fapi.binance.com/fapi/v1/fundingRate",
            params={"symbol": symbol, "startTime": cur_ms, "endTime": end_ms, "limit": 1000},
            timeout=20,
        )
        resp.raise_for_status()
        batch = resp.json()
        if not batch:
            break
        for r in batch:
            ts = (int(r["fundingTime"]) + 500) // 1000
            fmap[ts] = float(r["fundingRate"])
        last_ms = int(batch[-1]["fundingTime"])
        if len(batch) < 1000 or last_ms + 1000 > end_ms:
            break
        cur_ms = last_ms + 1000
        time.sleep(0.08)
    return fmap


def _fetch_oi_day(symbol: str, day_str: str) -> List[Tuple[int, float, float, float, float, float, float]]:
    url = f"https://data.binance.vision/data/futures/um/daily/metrics/{symbol}/{symbol}-metrics-{day_str}.zip"
    for attempt in range(3):
        try:
            resp = _session().get(url, timeout=20)
            if resp.status_code in (404, 403):
                return []
            resp.raise_for_status()
            rows = []
            with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
                for name in zf.namelist():
                    if not name.endswith(".csv"):
                        continue
                    with zf.open(name) as raw_f:
                        for r in csv.reader(io.TextIOWrapper(raw_f, encoding="utf-8")):
                            if not r or not r[0] or not r[0][0].isdigit():
                                continue
                            dt = datetime.strptime(r[0].strip(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                            ts = int(dt.timestamp())
                            if ts % 3600 not in (0, 3300):
                                continue
                            def _f(idx: int) -> float:
                                return float(r[idx]) if (idx < len(r) and r[idx] != "") else 0.0
                            rows.append((ts, _f(2), _f(3), _f(4), _f(5), _f(6), _f(7)))
            return rows
        except Exception:
            if attempt == 2:
                return []
            time.sleep(0.3 * (attempt + 1))
    return []


def main() -> None:
    parser = argparse.ArgumentParser(description="Tải dữ liệu lịch sử 7 năm (Klines + OI + Funding) cho BTC H2B-V2")
    parser.add_argument("--symbol", default="BTCUSDT")
    parser.add_argument("--start-date", default="2020-01-01")
    parser.add_argument("--end-date", default=datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    args = parser.parse_args()

    start_dt = datetime.strptime(args.start_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    end_dt = datetime.strptime(args.end_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    start_ts = int(start_dt.timestamp())
    now_closed_1h = (int(time.time()) // 3600 - 1) * 3600
    end_ts = min(int(end_dt.timestamp()) + 86399, now_closed_1h)

    months = []
    y, m = start_dt.year, start_dt.month
    while (y, m) <= (end_dt.year, end_dt.month):
        months.append((y, m))
        m = 1 if m == 12 else m + 1
        y = y + 1 if m == 1 else y

    print(f"1. Đang tải Klines 1H {args.symbol} ({args.start_date} -> {args.end_date})...", flush=True)
    klines_by_ts: Dict[int, Tuple] = {}
    missing_months = []
    with ThreadPoolExecutor(max_workers=12) as ex:
        fmap_k = {ex.submit(_fetch_kline_month, args.symbol, yy, mm): (yy, mm) for (yy, mm) in months}
        for fut in as_completed(fmap_k):
            yy, mm = fmap_k[fut]
            rows = fut.result()
            if rows:
                for row in rows:
                    if start_ts <= row[0] <= end_ts:
                        klines_by_ts[row[0]] = row
            else:
                missing_months.append((yy, mm))

    for yy, mm in sorted(missing_months):
        ms = max(start_ts, int(datetime(yy, mm, 1, tzinfo=timezone.utc).timestamp()))
        ny, nm = (yy + 1, 1) if mm == 12 else (yy, mm + 1)
        me = min(end_ts, int(datetime(ny, nm, 1, tzinfo=timezone.utc).timestamp()) - 3600)
        if ms <= me:
            for row in _fetch_rest_klines_1h(args.symbol, ms, me):
                klines_by_ts[row[0]] = row

    ordered_klines = [klines_by_ts[k] for k in sorted(klines_by_ts)]
    print(f"   -> {len(ordered_klines):,} nến 1H sạch.", flush=True)

    print("2. Đang tải Funding Rate 8H...", flush=True)
    fund_map = _fetch_funding_all(args.symbol, start_ts, end_ts + 3600)
    fund_out = Path("data/history/BTCUSDT_funding.csv")
    fund_out.parent.mkdir(parents=True, exist_ok=True)
    with open(fund_out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["timestamp", "funding_rate"])
        for k in sorted(fund_map):
            w.writerow([k, f"{fund_map[k]:.8f}"])
    fund_ts = sorted(fund_map.keys())
    print(f"   -> {len(fund_map):,} kỳ Funding 8H.", flush=True)

    print("3. Đang tải Open Interest & Trader Metrics (từ 2021-12-01)...", flush=True)
    oi_start = max(date(2021, 12, 1), start_dt.date())
    days = []
    cur_d = oi_start
    while cur_d <= end_dt.date():
        days.append(cur_d.strftime("%Y-%m-%d"))
        cur_d += timedelta(days=1)

    oi_by_ts: Dict[int, Tuple] = {}
    with ThreadPoolExecutor(max_workers=24) as ex:
        for fut in as_completed([ex.submit(_fetch_oi_day, args.symbol, d) for d in days]):
            for row in fut.result():
                oi_by_ts[row[0]] = row
    oi_ts = sorted(oi_by_ts.keys())
    oi_rows = [oi_by_ts[k] for k in oi_ts]
    print(f"   -> {len(oi_rows):,} mốc OI/Trader.", flush=True)

    header = [
        "timestamp", "open", "high", "low", "close", "volume", "quote_volume",
        "trades", "taker_buy_volume", "taker_buy_quote_volume", "open_interest",
        "open_interest_usd", "top_trader_acc_ls_ratio", "top_trader_pos_ls_ratio",
        "global_acc_ls_ratio", "taker_ls_vol_ratio", "latest_funding_rate",
    ]
    full_out = Path("data/history/BTCUSDT_futures_1h_2020_2026_v2.csv")
    sealed_out = Path("data/history/BTCUSDT_futures_1h_sealed_v2.csv")
    sealed_cut = int(datetime(2025, 11, 1, tzinfo=timezone.utc).timestamp())

    with open(full_out, "w", newline="", encoding="utf-8") as ff, open(sealed_out, "w", newline="", encoding="utf-8") as fs:
        wf = csv.writer(ff)
        ws = csv.writer(fs)
        wf.writerow(header)
        ws.writerow(header)
        for row in ordered_klines:
            close_ts = row[0] + 3600
            mi = bisect.bisect_right(oi_ts, close_ts) - 1
            oi_cols = list(oi_rows[mi][1:]) if (mi >= 0 and close_ts - oi_ts[mi] <= 7200) else [0.0] * 6
            fi = bisect.bisect_right(fund_ts, close_ts) - 1
            fr = fund_map[fund_ts[fi]] if fi >= 0 else 0.0
            full_row = [*row, *oi_cols, fr]
            wf.writerow(full_row)
            if row[0] >= sealed_cut:
                ws.writerow(full_row)

    print(f"Hoàn tất! Đã lưu {full_out} và {sealed_out}.", flush=True)


if __name__ == "__main__":
    main()
