"""
Backtest Engine chạy tuần tự từng nến 1H, hỗ trợ cả đơn chiến lược (`run_backtest`)
và danh mục đa nhánh 3-Engine (`run_multi_engine_backtest`), đồng bộ đa khung 4H/1D
tuyệt đối không lookahead bias và trừ chi phí spread thực tế.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from src.backtest.metrics import BacktestReport, build_report
from src.data.pipeline import align_higher_timeframe, timeframe_to_seconds
from src.features.registry import slice_features_at
from src.models import Candle, MarketContext, SignalCandidate, TradePlan
from src.risk.trade_planner import TradePlanner
from src.strategy.base import BaseStrategy
from src.strategy.factory import EngineSpec


def build_market_context(
    display_symbol: str,
    i_1h: int,
    idx_4h: int,
    idx_1d: Optional[int],
    candles_1h: List[Candle],
    candles_4h: List[Candle],
    candles_1d: List[Candle],
    features_1h: Dict[str, List[Optional[float]]],
    features_4h: Dict[str, List[Optional[float]]],
    features_1d: Dict[str, List[Optional[float]]],
    window_1h: int = 220,
    window_4h: int = 50,
) -> MarketContext:
    """Dựng MarketContext tại đúng chỉ số nến đã đóng (không lookahead)."""
    recent_1h_start = max(0, i_1h - window_1h + 1)
    recent_4h_start = max(0, idx_4h - window_4h + 1)
    ema20_4h_series = features_4h.get("ema_20")

    f1d_cur = slice_features_at(features_1d, idx_1d) if idx_1d is not None else {}
    f1d_prev = (
        slice_features_at(features_1d, idx_1d - 1)
        if idx_1d is not None and idx_1d >= 1
        else {}
    )
    recent_1d = (
        candles_1d[max(0, idx_1d - 5) : idx_1d + 1] if idx_1d is not None else []
    )

    return MarketContext(
        symbol=display_symbol,
        candle_1h=candles_1h[i_1h],
        features_1h=slice_features_at(features_1h, i_1h),
        recent_1h_candles=candles_1h[recent_1h_start : i_1h + 1],
        candle_4h=candles_4h[idx_4h],
        features_4h=slice_features_at(features_4h, idx_4h),
        recent_4h_candles=candles_4h[recent_4h_start : idx_4h + 1],
        recent_4h_ema_fast=(
            ema20_4h_series[recent_4h_start : idx_4h + 1]
            if ema20_4h_series is not None
            else []
        ),
        candle_1d=candles_1d[idx_1d] if idx_1d is not None else None,
        features_1d=f1d_cur,
        features_1d_prev=f1d_prev,
        recent_1d_candles=recent_1d,
    )


def run_multi_engine_backtest(
    candles_1h: List[Candle],
    candles_4h: List[Candle],
    candles_1d: List[Candle],
    features_1h: Dict[str, List[Optional[float]]],
    features_4h: Dict[str, List[Optional[float]]],
    features_1d: Dict[str, List[Optional[float]]],
    engines: List[EngineSpec],
    backtest_cfg: Dict[str, Any],
    portfolio_cfg: Optional[Dict[str, Any]] = None,
    display_symbol: str = "BTCUSDT",
    entry_tf: str = "1h",
    trend_tf: str = "4h",
    macro_tf: str = "1d",
    bars_per_year: Optional[float] = None,
) -> Tuple[List[TradePlan], List[float], BacktestReport]:
    """
    Chạy backtest danh mục Multi-Engine tuần tự trên từng nến entry (vd 15m/30m/1h).
    Mỗi nhánh quản lý vị thế & cooldown độc lập và đóng góp vào equity curve chung theo `risk_pct`.
    Hỗ trợ cả 2 chế độ khớp lệnh:
    - `execution_mode="close"` (mặc định của nhánh Vàng, tương thích ngược tuyệt đối).
    - `execution_mode="next_open"` (nhánh BTC: vào/thoát lệnh chủ động tại đúng Open[t+1]).
    """
    initial_capital = float(backtest_cfg.get("initial_capital", 10000.0))
    spread_usd = float(backtest_cfg.get("spread_usd", 0.0))
    spread_bps = float(backtest_cfg.get("spread_bps", 1.5))
    tp1_close_ratio = float(backtest_cfg.get("tp1_close_ratio", 0.5))
    execution_mode = str(backtest_cfg.get("execution_mode", "close")).lower()
    max_total_open = int((portfolio_cfg or {}).get("max_total_open_signals", len(engines)))
    entry_tf_sec = timeframe_to_seconds(entry_tf)

    aligned_4h = align_higher_timeframe(candles_1h, entry_tf, candles_4h, trend_tf)
    aligned_1d = align_higher_timeframe(candles_1h, entry_tf, candles_1d, macro_tf)

    active_by_engine: Dict[str, List[TradePlan]] = {e.name: [] for e in engines}
    pending_entries: Dict[str, Optional[SignalCandidate]] = {e.name: None for e in engines}
    pending_exits: Dict[str, bool] = {e.name: False for e in engines}
    last_close_idx: Dict[str, int] = {e.name: -10**9 for e in engines}
    closed_trades: List[TradePlan] = []
    trade_net_r: List[float] = []

    equity = initial_capital
    equity_curve: List[float] = [equity]

    def _finalize_trade(eng_name: str, trade: TradePlan, bar_idx: int) -> None:
        nonlocal equity
        effective_spread = (
            spread_usd
            if spread_usd > 0
            else (trade.entry * spread_bps / 10000.0)
        )
        spread_r = (
            (effective_spread / trade.risk_distance)
            if trade.risk_distance > 0
            else 0.0
        )
        net_r = (trade.realized_r or 0.0) - spread_r
        trade.realized_r = round(net_r, 4)

        pnl_usd = equity * (trade.risk_pct / 100.0) * net_r
        equity = max(0.0, equity + pnl_usd)
        equity_curve.append(equity)

        closed_trades.append(trade)
        trade_net_r.append(net_r)
        last_close_idx[eng_name] = bar_idx

    for i, candle in enumerate(candles_1h):
        # 0. Chế độ next_open: khớp lệnh thoát/vào chờ sẵn tại đúng Open[i]
        if execution_mode == "next_open":
            for eng in engines:
                if pending_exits[eng.name] and active_by_engine[eng.name]:
                    for trade in active_by_engine[eng.name]:
                        eng.planner.close_on_signal_exit(
                            trade, exit_price=candle.open, closed_time=candle.timestamp
                        )
                        _finalize_trade(eng.name, trade, i)
                    active_by_engine[eng.name] = []
                    pending_exits[eng.name] = False

                cand = pending_entries[eng.name]
                pending_entries[eng.name] = None
                if cand is not None:
                    total_open_now = sum(len(v) for v in active_by_engine.values())
                    if (
                        total_open_now < max_total_open
                        and len(active_by_engine[eng.name]) < eng.planner.max_active_signals
                    ):
                        fill_cand = SignalCandidate(
                            symbol=cand.symbol,
                            direction=cand.direction,
                            timestamp=cand.timestamp,
                            entry_price=candle.open,
                            atr_1h=cand.atr_1h,
                            confidence=cand.confidence,
                            trend_summary=cand.trend_summary,
                            setup_reason=cand.setup_reason,
                            strategy_name=cand.strategy_name,
                            strategy_label=cand.strategy_label,
                            signal_tag=cand.signal_tag,
                            risk_pct_override=cand.risk_pct_override,
                        )
                        recent_slice = candles_1h[max(0, i - 120) : i]
                        plan = eng.planner.build_plan(
                            candidate=fill_cand,
                            recent_1h_candles=recent_slice,
                            display_symbol=display_symbol,
                        )
                        if plan is not None:
                            active_by_engine[eng.name].append(plan)

        # 1. Cập nhật tất cả lệnh đang mở của từng nhánh trên nến hiện tại (SL kiểm tra trước)
        for eng in engines:
            still_open: List[TradePlan] = []
            for trade in active_by_engine[eng.name]:
                eng.planner.evaluate_active_trade(
                    trade, candle, tp1_close_ratio=tp1_close_ratio
                )
                if trade.is_open:
                    still_open.append(trade)
                else:
                    _finalize_trade(eng.name, trade, i)
            active_by_engine[eng.name] = still_open

        idx_4h = aligned_4h[i]
        idx_1d = aligned_1d[i]
        if idx_4h is None:
            continue

        ctx: Optional[MarketContext] = None
        total_open = sum(len(v) for v in active_by_engine.values())

        # 2. Đánh giá tín hiệu thoát chủ động (should_exit) & tín hiệu vào mới cho từng nhánh
        for eng in engines:
            if ctx is None:
                ctx = build_market_context(
                    display_symbol=display_symbol,
                    i_1h=i,
                    idx_4h=idx_4h,
                    idx_1d=idx_1d,
                    candles_1h=candles_1h,
                    candles_4h=candles_4h,
                    candles_1d=candles_1d,
                    features_1h=features_1h,
                    features_4h=features_4h,
                    features_1d=features_1d,
                )

            # Kiểm tra tín hiệu thoát chủ động cho các lệnh đang mở của nhánh
            if active_by_engine[eng.name]:
                for trade in list(active_by_engine[eng.name]):
                    exit_reason = eng.strategy.should_exit(ctx, trade)
                    if exit_reason is not None:
                        if execution_mode == "next_open":
                            if i + 1 < len(candles_1h):
                                pending_exits[eng.name] = True
                        else:
                            eng.planner.close_on_signal_exit(
                                trade,
                                exit_price=candle.close,
                                closed_time=candle.timestamp + entry_tf_sec,
                            )
                            _finalize_trade(eng.name, trade, i)
                            active_by_engine[eng.name].remove(trade)
                            total_open = sum(len(v) for v in active_by_engine.values())

            can_open = (
                total_open < max_total_open
                and len(active_by_engine[eng.name]) < eng.planner.max_active_signals
                and (i - last_close_idx[eng.name]) >= eng.planner.cooldown_bars_after_close
            )

            # Luôn gọi evaluate để đồng bộ mốc nến khung lớn mới đóng, chỉ mở lệnh nếu `can_open`
            candidate = eng.strategy.evaluate(ctx)
            if not can_open or candidate is None:
                continue

            if execution_mode == "next_open":
                if i + 1 < len(candles_1h):
                    pending_entries[eng.name] = candidate
            else:
                plan = eng.planner.build_plan(
                    candidate=candidate,
                    recent_1h_candles=ctx.recent_1h_candles,
                    display_symbol=display_symbol,
                )
                if plan is not None:
                    active_by_engine[eng.name].append(plan)
                    total_open += 1

    report = build_report(
        trades=closed_trades,
        trade_net_r=trade_net_r,
        equity_curve=equity_curve,
        initial_capital=initial_capital,
        total_bars_1h=len(candles_1h),
        entry_tf_sec=entry_tf_sec,
        bars_per_year=bars_per_year if bars_per_year is not None else (252.0 * 23.0),
    )
    return closed_trades, equity_curve, report


def run_backtest(
    candles_1h: List[Candle],
    candles_4h: List[Candle],
    candles_1d: List[Candle],
    features_1h: Dict[str, List[Optional[float]]],
    features_4h: Dict[str, List[Optional[float]]],
    features_1d: Dict[str, List[Optional[float]]],
    strategy: BaseStrategy,
    planner: TradePlanner,
    backtest_cfg: Dict[str, Any],
    display_symbol: str = "BTCUSDT",
) -> Tuple[List[TradePlan], List[float], BacktestReport]:
    """Wrapper tương thích ngược cho chế độ đơn chiến lược (1-Engine)."""
    risk_pct = float(backtest_cfg.get("risk_per_trade_pct", planner.risk_pct))
    planner.risk_pct = risk_pct
    spec = EngineSpec(
        name=getattr(strategy, "name", "btc_h2b_v2_orderflow"),
        label=getattr(strategy, "label", "BTC H2B-V2 QUANT"),
        tag=getattr(strategy, "tag", "H2BV2"),
        risk_pct=risk_pct,
        strategy=strategy,
        planner=planner,
    )
    return run_multi_engine_backtest(
        candles_1h=candles_1h,
        candles_4h=candles_4h,
        candles_1d=candles_1d,
        features_1h=features_1h,
        features_4h=features_4h,
        features_1d=features_1d,
        engines=[spec],
        backtest_cfg=backtest_cfg,
        portfolio_cfg={"max_total_open_signals": planner.max_active_signals},
        display_symbol=display_symbol,
    )
