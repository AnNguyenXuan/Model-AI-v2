"""
Tính các chỉ số định lượng chuẩn từ kết quả backtest Multi-Engine:
Win Rate, TP1 Hit Rate, Profit Factor, Expectancy (R), Total Return, Max Drawdown,
Sharpe Ratio, phân bổ theo từng Engine và bảng thống kê từng năm (Year-by-Year).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List

from src.models import TradePlan, TradeStatus


@dataclass
class YearlyStat:
    year: int
    trades: int
    wins: int
    win_rate_pct: float
    tp1_rate_pct: float
    profit_factor: float
    total_r: float
    expectancy_r: float


@dataclass
class StrategyStat:
    strategy_name: str
    strategy_label: str
    risk_pct: float
    trades: int
    wins: int
    win_rate_pct: float
    tp1_rate_pct: float
    profit_factor: float
    total_r: float
    expectancy_r: float


@dataclass
class BacktestReport:
    total_trades: int
    win_trades: int
    loss_trades: int
    tp1_hit_rate_pct: float
    win_rate_pct: float
    profit_factor: float
    expectancy_r: float
    total_r: float
    initial_capital: float
    final_capital: float
    total_return_pct: float
    max_drawdown_pct: float
    sharpe_ratio: float
    avg_bars_held: float
    status_breakdown: Dict[str, int]
    strategy_stats: List[StrategyStat] = field(default_factory=list)
    yearly_stats: List[YearlyStat] = field(default_factory=list)


def compute_pct_returns(equity_curve: List[float]) -> List[float]:
    returns: List[float] = []
    for i in range(1, len(equity_curve)):
        prev = equity_curve[i - 1]
        if prev > 0:
            returns.append((equity_curve[i] - prev) / prev)
    return returns


def compute_sharpe_ratio(
    pct_returns: List[float],
    periods_per_year: float = 252.0,
    risk_free_rate_annual: float = 0.0,
) -> float:
    if len(pct_returns) < 2:
        return 0.0
    rf_per_period = risk_free_rate_annual / periods_per_year
    excess = [r - rf_per_period for r in pct_returns]
    mean_ret = sum(excess) / len(excess)
    variance = sum((r - mean_ret) ** 2 for r in excess) / (len(excess) - 1)
    std = math.sqrt(variance)
    if std == 0.0:
        return 0.0
    return (mean_ret / std) * math.sqrt(periods_per_year)


def compute_max_drawdown_pct(equity_curve: List[float]) -> float:
    if not equity_curve:
        return 0.0
    peak = equity_curve[0]
    max_dd = 0.0
    for value in equity_curve:
        if value > peak:
            peak = value
        if peak > 0:
            dd = (peak - value) / peak * 100.0
            if dd > max_dd:
                max_dd = dd
    return max_dd


def _compute_strategy_stats(
    trades: List[TradePlan], trade_net_r: List[float]
) -> List[StrategyStat]:
    by_strat: Dict[str, List[tuple[TradePlan, float]]] = {}
    for t, r in zip(trades, trade_net_r):
        by_strat.setdefault(t.strategy_name, []).append((t, r))

    stats: List[StrategyStat] = []
    for s_name, items in by_strat.items():
        n = len(items)
        rs = [r for _, r in items]
        wins = [r for r in rs if r > 0]
        losses = [r for r in rs if r <= 0]
        tp1_hits = sum(
            1
            for t, _ in items
            if t.tp1_hit_time is not None
            or t.status in (TradeStatus.TP1_HIT, TradeStatus.TP2_HIT, TradeStatus.BE_HIT)
        )
        gp = sum(wins)
        gl = abs(sum(losses))
        pf = (gp / gl) if gl > 0 else float("inf")
        tot_r = sum(rs)
        sample = items[0][0]
        stats.append(
            StrategyStat(
                strategy_name=s_name,
                strategy_label=sample.strategy_label,
                risk_pct=sample.risk_pct,
                trades=n,
                wins=len(wins),
                win_rate_pct=len(wins) / n * 100.0,
                tp1_rate_pct=tp1_hits / n * 100.0,
                profit_factor=pf,
                total_r=tot_r,
                expectancy_r=tot_r / n,
            )
        )
    return stats


def _compute_yearly_stats(
    trades: List[TradePlan], trade_net_r: List[float], entry_tf_sec: int = 3600
) -> List[YearlyStat]:
    by_year: Dict[int, List[tuple[TradePlan, float]]] = {}
    for t, r in zip(trades, trade_net_r):
        yr = datetime.fromtimestamp(t.timestamp + entry_tf_sec, tz=timezone.utc).year
        by_year.setdefault(yr, []).append((t, r))

    stats: List[YearlyStat] = []
    for yr in sorted(by_year.keys()):
        items = by_year[yr]
        n = len(items)
        rs = [r for _, r in items]
        wins = [r for r in rs if r > 0]
        losses = [r for r in rs if r <= 0]
        tp1_hits = sum(
            1
            for t, _ in items
            if t.tp1_hit_time is not None
            or t.status in (TradeStatus.TP1_HIT, TradeStatus.TP2_HIT, TradeStatus.BE_HIT)
        )
        gp = sum(wins)
        gl = abs(sum(losses))
        pf = (gp / gl) if gl > 0 else float("inf")
        tot_r = sum(rs)
        stats.append(
            YearlyStat(
                year=yr,
                trades=n,
                wins=len(wins),
                win_rate_pct=len(wins) / n * 100.0,
                tp1_rate_pct=tp1_hits / n * 100.0,
                profit_factor=pf,
                total_r=tot_r,
                expectancy_r=tot_r / n,
            )
        )
    return stats


def build_report(
    trades: List[TradePlan],
    trade_net_r: List[float],
    equity_curve: List[float],
    initial_capital: float,
    total_bars_1h: int,
    entry_tf_sec: int = 3600,
    bars_per_year: float = 252.0 * 23.0,
) -> BacktestReport:
    total_trades = len(trades)
    final_capital = equity_curve[-1] if equity_curve else initial_capital
    total_return_pct = (
        ((final_capital - initial_capital) / initial_capital * 100.0)
        if initial_capital > 0
        else 0.0
    )

    breakdown: Dict[str, int] = {}
    for t in trades:
        key = t.status.value
        breakdown[key] = breakdown.get(key, 0) + 1

    if total_trades == 0:
        return BacktestReport(
            total_trades=0,
            win_trades=0,
            loss_trades=0,
            tp1_hit_rate_pct=0.0,
            win_rate_pct=0.0,
            profit_factor=0.0,
            expectancy_r=0.0,
            total_r=0.0,
            initial_capital=initial_capital,
            final_capital=final_capital,
            total_return_pct=0.0,
            max_drawdown_pct=0.0,
            sharpe_ratio=0.0,
            avg_bars_held=0.0,
            status_breakdown=breakdown,
            strategy_stats=[],
            yearly_stats=[],
        )

    wins = [r for r in trade_net_r if r > 0]
    losses = [r for r in trade_net_r if r <= 0]
    tp1_hits = sum(
        1
        for t in trades
        if t.tp1_hit_time is not None
        or t.status in (TradeStatus.TP1_HIT, TradeStatus.TP2_HIT, TradeStatus.BE_HIT)
    )

    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else float("inf")

    total_r = sum(trade_net_r)
    expectancy_r = total_r / total_trades
    avg_bars = sum(t.bars_held for t in trades) / total_trades

    years = max(total_bars_1h / bars_per_year, 1.0 / 12.0)
    trades_per_year = max(total_trades / years, 1.0)
    pct_returns = compute_pct_returns(equity_curve)
    sharpe = compute_sharpe_ratio(pct_returns, periods_per_year=trades_per_year)

    return BacktestReport(
        total_trades=total_trades,
        win_trades=len(wins),
        loss_trades=len(losses),
        tp1_hit_rate_pct=tp1_hits / total_trades * 100.0,
        win_rate_pct=len(wins) / total_trades * 100.0,
        profit_factor=profit_factor,
        expectancy_r=expectancy_r,
        total_r=total_r,
        initial_capital=initial_capital,
        final_capital=final_capital,
        total_return_pct=total_return_pct,
        max_drawdown_pct=compute_max_drawdown_pct(equity_curve),
        sharpe_ratio=sharpe,
        avg_bars_held=avg_bars,
        status_breakdown=breakdown,
        strategy_stats=_compute_strategy_stats(trades, trade_net_r),
        yearly_stats=_compute_yearly_stats(trades, trade_net_r, entry_tf_sec=entry_tf_sec),
    )


def format_report(report: BacktestReport, symbol: str = "XAUUSD") -> str:
    pf_str = "INF" if math.isinf(report.profit_factor) else f"{report.profit_factor:.2f}"
    n_eng = len(report.strategy_stats)
    title_tag = f"{n_eng}-ENGINE PORTFOLIO" if n_eng > 1 else "SWING 4H/1D"
    lines = [
        f"============== BÁO CÁO BACKTEST ({symbol} {title_tag}) ==============",
        f"  Tổng số lệnh:         {report.total_trades} (Thắng: {report.win_trades} | Thua: {report.loss_trades})",
        f"  Tỷ lệ chạm TP1:       {report.tp1_hit_rate_pct:.2f}%",
        f"  Win Rate (ròng > 0):  {report.win_rate_pct:.2f}%",
        f"  Profit Factor:        {pf_str}",
        f"  Expectancy (Kỳ vọng): {report.expectancy_r:+.3f} R / lệnh (Tổng: {report.total_r:+.2f} R)",
        f"  Vốn ban đầu -> cuối:  ${report.initial_capital:,.2f} -> ${report.final_capital:,.2f} ({report.total_return_pct:+.2f}%)",
        f"  Max Drawdown:         {report.max_drawdown_pct:.2f}%",
        f"  Sharpe Ratio (năm):   {report.sharpe_ratio:.2f}",
        f"  Thời gian giữ TB:     {report.avg_bars_held:.1f} nến 1H",
        f"  Phân bổ kết quả:      {report.status_breakdown}",
    ]

    if report.strategy_stats:
        lines.append("---------------------------------------------------------------------------")
        lines.append("  PHÂN BỔ THEO TỪNG ENGINE:")
        lines.append("  Nhánh            | Risk  | Lệnh | WinRate | TP1Rate |   PF  |  Tổng R  | Exp (R)")
        for s in report.strategy_stats:
            s_pf = "  INF" if math.isinf(s.profit_factor) else f"{s.profit_factor:5.2f}"
            lines.append(
                f"  {s.strategy_label:<16s} | {s.risk_pct:4.2f}% | {s.trades:4d} | {s.win_rate_pct:6.1f}% | "
                f"{s.tp1_rate_pct:6.1f}% | {s_pf} | {s.total_r:+8.2f} | {s.expectancy_r:+.3f}"
            )

    if report.yearly_stats:
        positive_years = sum(1 for y in report.yearly_stats if y.total_r > 0)
        lines.append("---------------------------------------------------------------------------")
        lines.append(
            f"  PHÂN TÍCH TỪNG NĂM ({positive_years}/{len(report.yearly_stats)} năm dương R):"
        )
        lines.append("  Năm  | Lệnh | WinRate | TP1Rate |   PF  |  Tổng R  | Exp (R)")
        for y in report.yearly_stats:
            y_pf = "  INF" if math.isinf(y.profit_factor) else f"{y.profit_factor:5.2f}"
            lines.append(
                f"  {y.year} | {y.trades:4d} | {y.win_rate_pct:6.1f}% | {y.tp1_rate_pct:6.1f}% | {y_pf} | {y.total_r:+8.2f} | {y.expectancy_r:+.3f}"
            )

    lines.append("===========================================================================")
    return "\n".join(lines)
