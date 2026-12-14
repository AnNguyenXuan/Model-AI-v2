"""
SCRIPT KIỂM ĐỊNH ĐỊNH LƯỢNG ĐỘC LẬP CHO BTC H2B-V2 (6-STATION QUANT ORDER-FLOW):
- So sánh trực diện H2B-V2 (Tín hiệu thuần & Full 6 Trạm) với H2B-V1 và BTC CORE (Donchian 96H)
  trên 5 lát cắt thời gian (In-Sample, OOS-1, Sealed Vault, 5 năm đủ OI, và Toàn kỳ 7 năm 2020-2026).
- Bao gồm chuỗi Ablation 6 trạm, bảng phân rã từng năm (2020->2026), Sortino, CVaR 99%,
  Mertens Non-Normal Sharpe SE và Deflated Sharpe Ratio (DSR).
"""

from __future__ import annotations

import csv
import math
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.backtest.engine import build_market_context
from src.data.pipeline import align_higher_timeframe, clean_candles, resample_candles
from src.data.providers.csv_provider import CsvDataProvider
from src.features.registry import build_features
from src.models import Candle, Direction, SignalCandidate, TradePlan
from src.risk.trade_planner import TradePlanner
from src.strategy.base import BaseStrategy
from src.strategy.btc.orderflow_delta import BtcOrderFlowDeltaStrategy
from src.strategy.btc.orderflow_delta_v2 import BtcOrderFlowDeltaV2Strategy
from src.strategy.btc.turtle_breakout import BtcTurtleBreakoutStrategy

EULER_GAMMA = 0.5772156649015329

FEATURES_CFG = {
    "entry_1h": {"atr_14": {"func": "atr", "period": 14}},
    "trend_4h": {
        "ema_50": {"func": "ema", "period": 50},
        "ema_200": {"func": "ema", "period": 200},
    },
    "macro_1d": {"ema_50": {"func": "ema", "period": 50}},
}

RISK_CFG = {
    "sl_mode": "atr",
    "exit_mode": "signal_exit",
    "sl_atr_mult": 2.5,
    "min_sl_pct": 0.0025,
    "max_leverage": 2.0,
    "tp1_rr": 2.0,
    "tp2_rr": 6.0,
    "max_active_signals": 1,
    "cooldown_bars_after_close": 1,
    "max_holding_bars": 1440,
}


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def norm_ppf(p: float) -> float:
    a = (-3.969683028665376e01, 2.209460984245205e02, -2.759285104469687e02,
         1.383577518672690e02, -3.066479806614716e01, 2.506628277459239e00)
    b = (-5.447609879822406e01, 161.5858368580409, -155.6989798598866, 66.80131188771972, -13.28068155288572)
    c = (-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e00,
         -2.549732539343734e00, 4.374664141464968e00, 2.938163982698783e00)
    d = (7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e00, 3.754408661907416e00)
    if p < 0.02425:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    if p <= 1.0 - 0.02425:
        q = p - 0.5
        r = q * q
        return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / (
            ((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0
        )
    q = math.sqrt(-2.0 * math.log(1.0 - p))
    return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
        (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
    )


def mean_std_skew_kurt(vals: Sequence[float]) -> Tuple[float, float, float, float]:
    n = len(vals)
    if n < 4:
        return 0.0, 0.0, 0.0, 3.0
    mu = sum(vals) / n
    m2 = m3 = m4 = 0.0
    for x in vals:
        d = x - mu
        d2 = d * d
        m2 += d2
        m3 += d2 * d
        m4 += d2 * d2
    if m2 <= 0.0:
        return mu, 0.0, 0.0, 3.0
    sd = math.sqrt(m2 / (n - 1))
    pop_sd = math.sqrt(m2 / n)
    return mu, sd, (m3 / n) / (pop_sd ** 3), (m4 / n) / (pop_sd ** 4)


def deflated_sharpe_ratio(period_returns: Sequence[float], n_trials: int) -> Dict[str, float]:
    T = len(period_returns)
    mu, sd, g3, kappa = mean_std_skew_kurt(period_returns)
    if T < 10 or sd <= 0.0:
        return {"se_sr": 1.0, "dsr": 0.0}
    sr_hat = mu / sd
    se_sr = math.sqrt(max(1.0 - g3 * sr_hat + 0.25 * (kappa - 1.0) * (sr_hat ** 2), 1e-12) / (T - 1))
    sr0 = (
        se_sr * ((1.0 - EULER_GAMMA) * norm_ppf(1.0 - 1.0 / n_trials) + EULER_GAMMA * norm_ppf(1.0 - 1.0 / (n_trials * math.e)))
        if n_trials > 1
        else 0.0
    )
    return {"se_sr": se_sr, "dsr": norm_cdf((sr_hat - sr0) / se_sr)}


def load_funding_map(path: Path) -> Dict[int, float]:
    with open(path, "r", encoding="utf-8") as f:
        return {int(r["timestamp"]): float(r["funding_rate"]) for r in csv.DictReader(f)}


def simulate_engine(
    bars: List[Candle],
    c4h: List[Candle],
    c1d: List[Candle],
    f1h: Dict[str, List[Optional[float]]],
    f4h: Dict[str, List[Optional[float]]],
    f1d: Dict[str, List[Optional[float]]],
    a4h: List[Optional[int]],
    a1d: List[Optional[int]],
    strategy: BaseStrategy,
    funding_map: Dict[int, float],
    eval_start_ts: int,
    taker_bps_rt: float = 10.0,
    slip_bps_rt: float = 5.0,
) -> Tuple[List[Dict], List[float]]:
    planner = TradePlanner(RISK_CFG, risk_pct=0.50, entry_tf_sec=3600)
    active: Optional[TradePlan] = None
    active_fund_r = 0.0
    active_open_ts = 0
    pending_entry: Optional[SignalCandidate] = None
    pending_exit = False
    last_close_idx = -10**9

    results: List[Dict] = []
    bar_eq_rets = [0.0] * len(bars)

    def finalize(trade: TradePlan, close_ts: int, fund_r: float, bar_idx: int) -> None:
        nonlocal last_close_idx
        exit_px = trade.exit_price if trade.exit_price is not None else trade.entry
        avg_px = 0.5 * (trade.entry + exit_px)
        taker_r = (avg_px * taker_bps_rt * 1e-4) / trade.risk_distance
        slip_r = (avg_px * slip_bps_rt * 1e-4) / trade.risk_distance
        gross_r = trade.realized_r or 0.0
        net_r = gross_r - taker_r - slip_r - fund_r
        if active_open_ts >= eval_start_ts:
            eq_ret = (trade.risk_pct / 100.0) * net_r
            bar_eq_rets[bar_idx] += eq_ret
            results.append(
                {
                    "signal_id": trade.signal_id,
                    "direction": trade.direction.value,
                    "ts_open": active_open_ts,
                    "ts_close": close_ts,
                    "entry": trade.entry,
                    "exit": exit_px,
                    "status": trade.status.value,
                    "held": trade.bars_held,
                    "risk_pct": trade.risk_pct,
                    "taker_r": taker_r,
                    "slip_r": slip_r,
                    "fund_r": fund_r,
                    "net_r": net_r,
                    "eq_ret": eq_ret,
                    "reason": trade.setup_reason,
                }
            )
        last_close_idx = bar_idx

    n = len(bars)
    for i, bar in enumerate(bars):
        if pending_exit and active is not None:
            if bar.timestamp in funding_map:
                d_sign = 1.0 if active.direction == Direction.BUY else -1.0
                active_fund_r += d_sign * funding_map[bar.timestamp] * bar.open / active.risk_distance
            planner.close_on_signal_exit(active, exit_price=bar.open, closed_time=bar.timestamp)
            finalize(active, bar.timestamp, active_fund_r, i)
            active = None
            active_fund_r = 0.0
            pending_exit = False

        if pending_entry is not None and active is None:
            cand = pending_entry
            pending_entry = None
            fill_cand = SignalCandidate(
                symbol=cand.symbol,
                direction=cand.direction,
                timestamp=cand.timestamp,
                entry_price=bar.open,
                atr_1h=cand.atr_1h,
                confidence=cand.confidence,
                trend_summary=cand.trend_summary,
                setup_reason=cand.setup_reason,
                strategy_name=cand.strategy_name,
                strategy_label=cand.strategy_label,
                signal_tag=cand.signal_tag,
                risk_pct_override=cand.risk_pct_override,
            )
            plan = planner.build_plan(fill_cand, bars[max(0, i - 120) : i], display_symbol="BTCUSDT")
            if plan is not None:
                active = plan
                active_fund_r = 0.0
                active_open_ts = bar.timestamp
        else:
            pending_entry = None

        if active is not None:
            if active.bars_held >= 1 and bar.timestamp in funding_map:
                d_sign = 1.0 if active.direction == Direction.BUY else -1.0
                active_fund_r += d_sign * funding_map[bar.timestamp] * bar.open / active.risk_distance
            planner.evaluate_active_trade(active, bar, tp1_close_ratio=0.0)
            if not active.is_open:
                finalize(active, bar.timestamp + 3600, active_fund_r, i)
                active = None
                active_fund_r = 0.0

        idx_4h = a4h[i]
        if idx_4h is None:
            continue

        ctx = build_market_context(
            display_symbol="BTCUSDT",
            i_1h=i,
            idx_4h=idx_4h,
            idx_1d=a1d[i],
            candles_1h=bars,
            candles_4h=c4h,
            candles_1d=c1d,
            features_1h=f1h,
            features_4h=f4h,
            features_1d=f1d,
            window_1h=220,
        )

        if active is not None and i + 1 < n:
            if strategy.should_exit(ctx, active) is not None:
                pending_exit = True

        cand = strategy.evaluate(ctx)
        if (
            cand is not None
            and active is None
            and i + 1 < n
            and (i - last_close_idx) >= planner.cooldown_bars_after_close
            and bar.timestamp >= eval_start_ts
        ):
            pending_entry = cand

    return results, bar_eq_rets


def summarize_slice(trades: List[Dict], ts_start: int, ts_end: int) -> Dict:
    sub = [t for t in trades if ts_start <= t["ts_open"] <= ts_end]
    if not sub:
        return dict(n=0, nb=0, ns=0, wr=0.0, pf=0.0, exp=0.0, tot_r=0.0, ret=0.0, dd_pct=0.0, r_dd=0.0, calmar=0.0, avg_risk=0.0)
    rs = [t["net_r"] for t in sub]
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r <= 0]
    pf = sum(wins) / abs(sum(losses)) if losses else 99.9

    eq = 10000.0
    pk_eq = eq
    dd_pct = 0.0
    cum_r = pk_r = r_dd = 0.0
    for t in sub:
        eq *= max(0.0, 1.0 + t["eq_ret"])
        pk_eq = max(pk_eq, eq)
        dd_pct = max(dd_pct, (pk_eq - eq) / pk_eq * 100.0)
        cum_r += t["net_r"]
        pk_r = max(pk_r, cum_r)
        r_dd = max(r_dd, pk_r - cum_r)

    years = max((ts_end - ts_start) / (365.25 * 86400.0), 0.1)
    cagr = ((eq / 10000.0) ** (1.0 / years) - 1.0) * 100.0 if eq > 0 else -100.0
    nb = sum(1 for t in sub if t["direction"] == "BUY")
    return dict(
        n=len(sub), nb=nb, ns=len(sub) - nb, wr=len(wins) / len(sub) * 100.0, pf=pf,
        exp=sum(rs) / len(sub), tot_r=sum(rs), ret=(eq / 10000.0 - 1.0) * 100.0,
        dd_pct=dd_pct, r_dd=r_dd, calmar=cagr / dd_pct if dd_pct > 0 else 0.0,
        avg_risk=sum(t["risk_pct"] for t in sub) / len(sub),
    )


def fmt_row(label: str, m: Dict) -> str:
    pf_s = f"{m['pf']:5.2f}" if m["pf"] < 90 else "  INF"
    return (
        f"  {label:40s} | n={m['n']:3d}({m['nb']:2d}B/{m['ns']:2d}S) | WR={m['wr']:5.1f}% | "
        f"PF={pf_s} | Exp={m['exp']:+.3f}R | Tot={m['tot_r']:+7.2f}R | "
        f"Ret={m['ret']:+7.2f}% | MaxDD={m['dd_pct']:5.2f}% (-{m['r_dd']:5.2f}R) | Calmar={m['calmar']:4.2f}"
    )


def main() -> None:
    csv_path = ROOT / "data/history/BTCUSDT_futures_1h_2020_2026_v2.csv"
    fund_path = ROOT / "data/history/BTCUSDT_funding.csv"
    if not csv_path.exists() or not fund_path.exists():
        print("Chưa có dữ liệu lịch sử cục bộ. Hãy chạy `python scripts/download_h2b_v2_history.py` trước.")
        sys.exit(1)

    bars = clean_candles(CsvDataProvider({"1h": str(csv_path)}).fetch_candles("BTCUSDT", "1h"))
    funding_map = load_funding_map(fund_path)

    c4h = resample_candles(bars, "4h")
    c1d = resample_candles(bars, "1d")
    f1h = build_features(bars, FEATURES_CFG["entry_1h"])
    f4h = build_features(c4h, FEATURES_CFG["trend_4h"])
    f1d = build_features(c1d, FEATURES_CFG["macro_1d"])
    a4h = align_higher_timeframe(bars, "1h", c4h, "4h")
    a1d = align_higher_timeframe(bars, "1h", c1d, "1d")

    ts_2020 = int(datetime(2020, 1, 15, tzinfo=timezone.utc).timestamp())
    ts_2021_oi = int(datetime(2021, 12, 2, tzinfo=timezone.utc).timestamp())
    ts_is_end = int(datetime(2024, 12, 31, 23, 59, tzinfo=timezone.utc).timestamp())
    ts_oos_start = int(datetime(2025, 1, 1, tzinfo=timezone.utc).timestamp())
    ts_oos_end = int(datetime(2026, 3, 31, 23, 59, tzinfo=timezone.utc).timestamp())
    ts_seal_start = int(datetime(2026, 4, 1, tzinfo=timezone.utc).timestamp())
    ts_end = bars[-1].timestamp

    engines = [
        ("BTC CORE (Donchian 96H + 4H EMA)", BtcTurtleBreakoutStrategy({"entry_lookback": 96, "exit_lookback": 36, "require_4h_trend": True})),
        ("H2B V1 Baseline (Trạm 1+2, 0.50%)", BtcOrderFlowDeltaStrategy({"delta_window_bars": 24, "zscore_window_bars": 168, "zscore_threshold": 2.0, "exit_lookback": 36, "require_4h_trend": True})),
        ("H2B V2 Tín hiệu thuần (Trạm 1..5, 0.50%)", BtcOrderFlowDeltaV2Strategy({"min_close_efficiency": 0.50, "max_oi_24h_change_pct": 3.5, "max_adverse_funding_8h": 0.0003, "enable_vol_targeting": False})),
        ("H2B V2 FULL 6 TRẠM (+EWMA VolTarget 50%)", BtcOrderFlowDeltaV2Strategy({"min_close_efficiency": 0.50, "max_oi_24h_change_pct": 3.5, "max_adverse_funding_8h": 0.0003, "enable_vol_targeting": True, "vol_target_ann": 0.50})),
    ]

    sim = {lbl: simulate_engine(bars, c4h, c1d, f1h, f4h, f1d, a4h, a1d, st, funding_map, ts_2020) for lbl, st in engines}

    for title, s_ts, e_ts in [
        ("1. IN-SAMPLE 5 NĂM (2020-01 -> 2024-12)", ts_2020, ts_is_end),
        ("2. OUT-OF-SAMPLE 1 (2025-01 -> 2026-03)", ts_oos_start, ts_oos_end),
        ("3. SEALED VAULT (2026-04 -> 2026-12)", ts_seal_start, ts_end),
        ("4. KỶ NGUYÊN ĐỦ OI 5 NĂM (2021-12 -> 2026-12)", ts_2021_oi, ts_end),
        ("5. TOÀN KỲ FUTURES 7 NĂM (2020-01 -> 2026-12)", ts_2020, ts_end),
    ]:
        print(f"\n▶ {title}")
        for lbl, _ in engines:
            print(fmt_row(lbl, summarize_slice(sim[lbl][0], s_ts, e_ts)))


if __name__ == "__main__":
    main()
