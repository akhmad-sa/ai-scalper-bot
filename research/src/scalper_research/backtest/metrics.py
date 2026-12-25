"""Performance metrics matching DRP 4.2 plus fee-to-gross and execution stats."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any

from scalper_research.backtest.engine import TradeRecord


@dataclass(frozen=True)
class BacktestMetrics:
    symbol: str
    trade_count: int
    missed_fills: int
    fill_ratio: float
    win_rate: float
    profit_factor: float | None
    expectancy_usd: float
    expectancy_bps: float
    gross_pnl_usd: float
    gross_profit_usd: float
    gross_loss_usd: float
    total_fees_usd: float
    total_funding_usd: float
    net_pnl_usd: float
    fee_share_of_abs_gross_pnl: float | None
    fee_share_of_gross_profit: float | None
    max_drawdown_pct: float
    sharpe_ratio: float
    sortino_ratio: float
    avg_hold_minutes: float
    final_equity_usd: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def compute_metrics(
    *,
    symbol: str,
    trades: list[TradeRecord],
    equity_curve: list[float],
    initial_equity_usd: float,
    missed_fills: int = 0,
    bars_per_year: float = 525_600.0,
) -> BacktestMetrics:
    """Compute complete DRP 4.2 metrics honestly without hiding fee drag."""
    n = len(trades)
    total_attempts = n + missed_fills
    fill_ratio = (n / total_attempts) if total_attempts > 0 else 0.0

    gross_pnl = sum(t.gross_pnl_usd for t in trades)
    gross_profit = sum(t.gross_pnl_usd for t in trades if t.gross_pnl_usd > 0.0)
    gross_loss = sum(t.gross_pnl_usd for t in trades if t.gross_pnl_usd < 0.0)
    total_fees = sum(t.total_fee_usd for t in trades)
    total_funding = sum(t.funding_usd for t in trades)
    net_pnl = sum(t.net_pnl_usd for t in trades)

    wins_net = [t for t in trades if t.net_pnl_usd > 0.0]
    losses_net = [t for t in trades if t.net_pnl_usd < 0.0]
    win_rate = (len(wins_net) / n) if n > 0 else 0.0

    sum_win_net = sum(t.net_pnl_usd for t in wins_net)
    sum_loss_net = abs(sum(t.net_pnl_usd for t in losses_net))
    profit_factor = (sum_win_net / sum_loss_net) if sum_loss_net > 0.0 else None

    expectancy_usd = (net_pnl / n) if n > 0 else 0.0
    expectancy_bps = (sum(t.net_bps for t in trades) / n) if n > 0 else 0.0

    fee_share_abs_gross = (total_fees / abs(gross_pnl)) if abs(gross_pnl) > 1e-12 else None
    fee_share_gross_profit = (total_fees / gross_profit) if gross_profit > 1e-12 else None
    avg_hold_min = (sum(t.hold_minutes for t in trades) / n) if n > 0 else 0.0

    peak = initial_equity_usd
    max_dd = 0.0
    curve = equity_curve or [initial_equity_usd]
    for eq in curve:
        if eq > peak:
            peak = eq
        if peak > 0.0:
            dd = (peak - eq) / peak
            if dd > max_dd:
                max_dd = dd

    # Bar-level Sharpe & Sortino from equity curve returns.
    returns: list[float] = []
    for i in range(1, len(curve)):
        if curve[i - 1] > 0.0:
            returns.append((curve[i] - curve[i - 1]) / curve[i - 1])

    if len(returns) >= 2:
        mean_r = sum(returns) / len(returns)
        var_r = sum((r - mean_r) ** 2 for r in returns) / len(returns)
        std_r = math.sqrt(var_r)
        sharpe = (mean_r / std_r * math.sqrt(bars_per_year)) if std_r > 1e-12 else 0.0
        downside = [r for r in returns if r < 0.0]
        if downside:
            down_var = sum(r * r for r in downside) / len(returns)
            down_std = math.sqrt(down_var)
            sortino = (mean_r / down_std * math.sqrt(bars_per_year)) if down_std > 1e-12 else 0.0
        else:
            sortino = 0.0
    else:
        sharpe = 0.0
        sortino = 0.0

    return BacktestMetrics(
        symbol=symbol,
        trade_count=n,
        missed_fills=missed_fills,
        fill_ratio=fill_ratio,
        win_rate=win_rate,
        profit_factor=profit_factor,
        expectancy_usd=expectancy_usd,
        expectancy_bps=expectancy_bps,
        gross_pnl_usd=gross_pnl,
        gross_profit_usd=gross_profit,
        gross_loss_usd=gross_loss,
        total_fees_usd=total_fees,
        total_funding_usd=total_funding,
        net_pnl_usd=net_pnl,
        fee_share_of_abs_gross_pnl=fee_share_abs_gross,
        fee_share_of_gross_profit=fee_share_gross_profit,
        max_drawdown_pct=max_dd * 100.0,
        sharpe_ratio=sharpe,
        sortino_ratio=sortino,
        avg_hold_minutes=avg_hold_min,
        final_equity_usd=curve[-1],
    )
