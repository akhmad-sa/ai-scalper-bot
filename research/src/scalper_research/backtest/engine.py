"""Chronological event-driven backtester with realistic execution friction.

Models:
- Maker / Taker fees from config (optional 10% BNB discount, off by default).
- Dynamic funding settlements using exact `funding_interval_hours` per symbol.
- Conservative queue-position fills for Post-Only limit orders.
- Dynamic slippage scaled by order notional impact and volatility (ATR bps).
- Configurable order latency (bars) with multiplier for 2x stress testing.
- Risk rules from config/risk.yaml (ATR sizing, daily DD halt, cooldown, max notional).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from scalper_research.backtest.features import MS_PER_DAY, BarInput
from scalper_research.config import RiskConfig, StrategiesConfig

Side = Literal["long", "short"]
OrderKind = Literal["maker", "taker"]


@dataclass(frozen=True)
class FundingEvent:
    ts_ms: int
    rate: float
    interval_hours: int = 8


@dataclass(frozen=True)
class EntrySignal:
    side: Side
    strategy: Literal["trend", "reversal"]
    order_kind: OrderKind
    stop_distance_price: float
    take_profit_price: float | None = None
    limit_price: float | None = None
    trailing_atr_mult: float | None = None
    max_hold_bars: int = 15
    max_chase_bars: int = 2


@dataclass(frozen=True)
class BacktestParams:
    initial_equity_usd: float = 10_000.0
    max_notional_usd: float = 1_000.0
    maker_bps: float = 2.0
    taker_bps: float = 5.0
    bnb_discount_enabled: bool = False
    risk_per_trade_pct: float = 0.25
    daily_max_drawdown_pct: float = 2.0
    consecutive_loss_limit: int = 3
    cooldown_minutes: int = 30
    slippage_cap_bps: float = 5.0
    base_spread_bps: float = 0.5
    impact_coeff: float = 50.0
    vol_slippage_coeff: float = 0.05
    queue_fraction: float = 0.5
    order_latency_bars: int = 1
    slippage_multiplier: float = 1.0
    latency_multiplier: int = 1
    bar_minutes: float = 1.0

    @classmethod
    def from_configs(
        cls,
        strategies: StrategiesConfig,
        risk: RiskConfig,
        *,
        max_notional_usd: float,
        initial_equity_usd: float = 10_000.0,
        slippage_multiplier: float = 1.0,
        latency_multiplier: int = 1,
    ) -> BacktestParams:
        tf = strategies.data.bar_timeframe
        tf_min = {"1s": 1 / 60, "5s": 5 / 60, "15s": 15 / 60, "1m": 1.0, "5m": 5.0}[tf]
        return cls(
            initial_equity_usd=initial_equity_usd,
            max_notional_usd=max_notional_usd,
            maker_bps=strategies.fees.maker_bps,
            taker_bps=strategies.fees.taker_bps,
            bnb_discount_enabled=strategies.fees.bnb_discount_enabled,
            risk_per_trade_pct=risk.sizing.risk_per_trade_pct,
            daily_max_drawdown_pct=risk.limits.daily_max_drawdown_pct,
            consecutive_loss_limit=risk.cooldown.consecutive_loss_limit,
            cooldown_minutes=risk.cooldown.cooldown_minutes,
            slippage_cap_bps=risk.limits.slippage_cap_bps,
            bar_minutes=tf_min,
            slippage_multiplier=slippage_multiplier,
            latency_multiplier=latency_multiplier,
        )

    def effective_fee_rate(self, kind: OrderKind) -> float:
        bps = self.maker_bps if kind == "maker" else self.taker_bps
        if self.bnb_discount_enabled:
            bps *= 0.9
        return bps / 10_000.0


@dataclass(frozen=True)
class TradeRecord:
    symbol: str
    strategy: str
    side: Side
    entry_bar: int
    exit_bar: int
    entry_ts_ms: int
    exit_ts_ms: int
    entry_price: float
    exit_price: float
    qty: float
    notional_usd: float
    entry_order_kind: OrderKind
    exit_order_kind: OrderKind
    gross_pnl_usd: float
    entry_fee_usd: float
    exit_fee_usd: float
    total_fee_usd: float
    funding_usd: float
    net_pnl_usd: float
    net_bps: float
    hold_minutes: float
    exit_reason: str


@dataclass
class _OpenPosition:
    strategy: str
    side: Side
    entry_bar: int
    entry_ts_ms: int
    entry_price: float
    qty: float
    notional_usd: float
    entry_order_kind: OrderKind
    entry_fee_usd: float
    stop_price: float
    take_profit_price: float | None
    trailing_distance: float | None
    max_hold_bars: int
    funding_usd: float = 0.0
    best_price: float = 0.0


@dataclass
class _PendingOrder:
    signal: EntrySignal
    activate_bar: int
    expire_bar: int
    qty: float
    limit_price: float | None
    queue_remaining_qty: float


@dataclass
class BacktestResult:
    symbol: str
    trades: list[TradeRecord]
    equity_curve: list[float]
    missed_fills: int
    daily_halts: int
    cooldown_triggers: int
    funding_events_applied: int


def compute_dynamic_slippage_bps(
    *,
    notional_usd: float,
    bar_quote_volume: float,
    atr_bps: float,
    params: BacktestParams,
) -> float:
    """Compute realistic adverse slippage in bps (scaled by `slippage_multiplier`)."""
    impact = 0.0
    if bar_quote_volume > 1e-12:
        impact = params.impact_coeff * (notional_usd / bar_quote_volume)
    raw = params.base_spread_bps * 0.5 + impact + params.vol_slippage_coeff * max(atr_bps, 0.0)
    capped = min(raw, params.slippage_cap_bps)
    return capped * params.slippage_multiplier


def calc_fee_usd(notional_usd: float, fee_rate: float) -> float:
    """Exact linear fee formula: notional * fee_rate."""
    return notional_usd * fee_rate


def calc_funding_cashflow_usd(
    side: Side, mark_price: float, qty: float, funding_rate: float
) -> float:
    """Return signed cashflow to trader equity (negative = trader pays funding).

    Binance USD-M rule:
    - When `funding_rate > 0`: longs pay shorts.
    - When `funding_rate < 0`: shorts pay longs.
    """
    notional = abs(mark_price * qty)
    payment = notional * funding_rate
    return -payment if side == "long" else payment


def run_event_driven_backtest(
    *,
    symbol: str,
    bars: list[BarInput],
    features: list[dict[str, float]],
    funding_events: list[FundingEvent],
    signal_fn: Callable[[int, BarInput, dict[str, float]], EntrySignal | None],
    params: BacktestParams,
) -> BacktestResult:
    """Simulate chronological bar-by-bar execution with no look-ahead."""
    if len(bars) != len(features):
        raise ValueError("bars and features must have equal length")

    funding_sorted = sorted(funding_events, key=lambda e: e.ts_ms)
    funding_idx = 0
    funding_applied = 0

    equity = params.initial_equity_usd
    equity_curve: list[float] = []
    trades: list[TradeRecord] = []
    position: _OpenPosition | None = None
    pending: _PendingOrder | None = None

    missed_fills = 0
    daily_halts = 0
    cooldown_triggers = 0
    consecutive_losses = 0
    cooldown_until_ms = -1
    active_day: int | None = None
    day_start_equity = equity
    halted_today = False

    latency_bars = max(1, params.order_latency_bars * params.latency_multiplier)

    def _close_position(
        bar_i: int,
        bar: BarInput,
        feat: dict[str, float],
        raw_exit_price: float,
        exit_kind: OrderKind,
        reason: str,
    ) -> None:
        nonlocal equity, position, consecutive_losses, cooldown_until_ms, cooldown_triggers
        assert position is not None

        if exit_kind == "taker":
            quote_vol = max(bar.close * bar.volume, 0.0)
            slip_bps = compute_dynamic_slippage_bps(
                notional_usd=raw_exit_price * position.qty,
                bar_quote_volume=quote_vol,
                atr_bps=feat.get("atr_bps", 0.0),
                params=params,
            )
            mult = (
                (1.0 - slip_bps / 10_000.0)
                if position.side == "long"
                else (1.0 + slip_bps / 10_000.0)
            )
            fill_price = raw_exit_price * mult
        else:
            fill_price = raw_exit_price

        exit_notional = fill_price * position.qty
        exit_fee = calc_fee_usd(exit_notional, params.effective_fee_rate(exit_kind))
        if position.side == "long":
            gross_pnl = (fill_price - position.entry_price) * position.qty
        else:
            gross_pnl = (position.entry_price - fill_price) * position.qty

        total_fee = position.entry_fee_usd + exit_fee
        net_pnl = gross_pnl - total_fee + position.funding_usd
        net_bps = (net_pnl / position.notional_usd * 10_000.0) if position.notional_usd > 0 else 0.0

        equity += gross_pnl - exit_fee
        hold_min = max(bar_i - position.entry_bar, 0) * params.bar_minutes
        trades.append(
            TradeRecord(
                symbol=symbol,
                strategy=position.strategy,
                side=position.side,
                entry_bar=position.entry_bar,
                exit_bar=bar_i,
                entry_ts_ms=position.entry_ts_ms,
                exit_ts_ms=bar.close_ts_ms,
                entry_price=position.entry_price,
                exit_price=fill_price,
                qty=position.qty,
                notional_usd=position.notional_usd,
                entry_order_kind=position.entry_order_kind,
                exit_order_kind=exit_kind,
                gross_pnl_usd=gross_pnl,
                entry_fee_usd=position.entry_fee_usd,
                exit_fee_usd=exit_fee,
                total_fee_usd=total_fee,
                funding_usd=position.funding_usd,
                net_pnl_usd=net_pnl,
                net_bps=net_bps,
                hold_minutes=hold_min,
                exit_reason=reason,
            )
        )
        if net_pnl < 0.0:
            consecutive_losses += 1
            if consecutive_losses >= params.consecutive_loss_limit:
                cooldown_until_ms = bar.close_ts_ms + params.cooldown_minutes * 60_000
                cooldown_triggers += 1
                consecutive_losses = 0
        else:
            consecutive_losses = 0
        position = None

    for i, (bar, feat) in enumerate(zip(bars, features, strict=True)):
        utc_day = bar.exchange_ts_ms // MS_PER_DAY
        if active_day is None or utc_day != active_day:
            active_day = utc_day
            day_start_equity = equity
            halted_today = False

        # 1) Apply any funding events whose settlement timestamp falls within this bar.
        while (
            funding_idx < len(funding_sorted)
            and funding_sorted[funding_idx].ts_ms <= bar.close_ts_ms
        ):
            fev = funding_sorted[funding_idx]
            funding_idx += 1
            if position is not None and fev.ts_ms >= position.entry_ts_ms:
                cashflow = calc_funding_cashflow_usd(
                    position.side, bar.open, position.qty, fev.rate
                )
                position.funding_usd += cashflow
                equity += cashflow
                funding_applied += 1

        # 2) Attempt to fill pending order if latency elapsed.
        if pending is not None and i >= pending.activate_bar and position is None:
            sig = pending.signal
            filled_price: float | None = None
            if sig.order_kind == "taker":
                quote_vol = max(bar.open * bar.volume, 0.0)
                slip_bps = compute_dynamic_slippage_bps(
                    notional_usd=bar.open * pending.qty,
                    bar_quote_volume=quote_vol,
                    atr_bps=feat.get("atr_bps", 0.0),
                    params=params,
                )
                mult = (
                    (1.0 + slip_bps / 10_000.0)
                    if sig.side == "long"
                    else (1.0 - slip_bps / 10_000.0)
                )
                filled_price = bar.open * mult
            else:
                assert pending.limit_price is not None
                lp = pending.limit_price
                if sig.side == "long":
                    crossed = bar.low < lp
                    touched = bar.low <= lp <= bar.high
                    opp_vol = max(bar.volume - bar.taker_buy_volume, 0.0)
                else:
                    crossed = bar.high > lp
                    touched = bar.low <= lp <= bar.high
                    opp_vol = max(bar.taker_buy_volume, 0.0)

                if crossed:
                    filled_price = lp
                elif touched:
                    pending.queue_remaining_qty -= opp_vol
                    if pending.queue_remaining_qty <= 0.0:
                        filled_price = lp

            if filled_price is not None:
                notional = filled_price * pending.qty
                entry_fee = calc_fee_usd(notional, params.effective_fee_rate(sig.order_kind))
                equity -= entry_fee
                stop_price = (
                    filled_price - sig.stop_distance_price
                    if sig.side == "long"
                    else filled_price + sig.stop_distance_price
                )
                atr_val = feat.get("atr", 0.0)
                trailing_dist = (
                    sig.trailing_atr_mult * atr_val
                    if (sig.trailing_atr_mult is not None and atr_val > 0.0)
                    else None
                )
                position = _OpenPosition(
                    strategy=sig.strategy,
                    side=sig.side,
                    entry_bar=i,
                    entry_ts_ms=bar.exchange_ts_ms,
                    entry_price=filled_price,
                    qty=pending.qty,
                    notional_usd=notional,
                    entry_order_kind=sig.order_kind,
                    entry_fee_usd=entry_fee,
                    stop_price=stop_price,
                    take_profit_price=sig.take_profit_price,
                    trailing_distance=trailing_dist,
                    max_hold_bars=sig.max_hold_bars,
                    best_price=filled_price,
                )
                pending = None
            elif i >= pending.expire_bar:
                missed_fills += 1
                pending = None

        # 3) Manage open position exits (SL checked conservatively before TP).
        if position is not None:
            if position.side == "long":
                if bar.low <= position.stop_price:
                    _close_position(i, bar, feat, position.stop_price, "taker", "stop_loss")
                elif (
                    position.take_profit_price is not None
                    and bar.high >= position.take_profit_price
                ):
                    _close_position(
                        i, bar, feat, position.take_profit_price, "maker", "take_profit"
                    )
                else:
                    if bar.high > position.best_price:
                        position.best_price = bar.high
                        if position.trailing_distance is not None:
                            new_stop = position.best_price - position.trailing_distance
                            if new_stop > position.stop_price:
                                position.stop_price = new_stop
                    if (i - position.entry_bar) >= position.max_hold_bars:
                        _close_position(i, bar, feat, bar.close, "taker", "max_hold")
            else:
                if bar.high >= position.stop_price:
                    _close_position(i, bar, feat, position.stop_price, "taker", "stop_loss")
                elif (
                    position.take_profit_price is not None and bar.low <= position.take_profit_price
                ):
                    _close_position(
                        i, bar, feat, position.take_profit_price, "maker", "take_profit"
                    )
                else:
                    if bar.low < position.best_price:
                        position.best_price = bar.low
                        if position.trailing_distance is not None:
                            new_stop = position.best_price + position.trailing_distance
                            if new_stop < position.stop_price:
                                position.stop_price = new_stop
                    if (i - position.entry_bar) >= position.max_hold_bars:
                        _close_position(i, bar, feat, bar.close, "taker", "max_hold")

        # 4) Mark-to-market equity and check daily max drawdown halt.
        unrealized = 0.0
        if position is not None:
            if position.side == "long":
                unrealized = (bar.close - position.entry_price) * position.qty
            else:
                unrealized = (position.entry_price - bar.close) * position.qty
        mtm_equity = equity + unrealized
        equity_curve.append(mtm_equity)

        if (
            not halted_today
            and day_start_equity > 0.0
            and ((day_start_equity - mtm_equity) / day_start_equity) * 100.0
            >= params.daily_max_drawdown_pct
        ):
            halted_today = True
            daily_halts += 1
            pending = None

        # 5) Generate new entry signal on close of bar `i` (activates at `i + latency_bars`).
        if (
            position is None
            and pending is None
            and not halted_today
            and bar.close_ts_ms >= cooldown_until_ms
            and i + latency_bars < len(bars)
        ):
            sig = signal_fn(i, bar, feat)
            if sig is not None and sig.stop_distance_price > 0.0 and bar.close > 0.0:
                risk_usd = equity * (params.risk_per_trade_pct / 100.0)
                qty_by_risk = risk_usd / sig.stop_distance_price
                qty_by_notional = params.max_notional_usd / bar.close
                qty = min(qty_by_risk, qty_by_notional)
                if qty > 0.0:
                    if sig.order_kind == "maker":
                        limit_price = sig.limit_price if sig.limit_price is not None else bar.close
                        queue_ahead = params.queue_fraction * max(bar.volume, 0.0)
                        expire_bar = i + latency_bars + max(sig.max_chase_bars, 0)
                    else:
                        limit_price = None
                        queue_ahead = 0.0
                        expire_bar = i + latency_bars
                    pending = _PendingOrder(
                        signal=sig,
                        activate_bar=i + latency_bars,
                        expire_bar=expire_bar,
                        qty=qty,
                        limit_price=limit_price,
                        queue_remaining_qty=queue_ahead,
                    )

    # Close any open position at the final bar so metrics reflect complete realized PnL.
    if position is not None and bars:
        _close_position(len(bars) - 1, bars[-1], features[-1], bars[-1].close, "taker", "eod")
        equity_curve[-1] = equity

    return BacktestResult(
        symbol=symbol,
        trades=trades,
        equity_curve=equity_curve,
        missed_fills=missed_fills,
        daily_halts=daily_halts,
        cooldown_triggers=cooldown_triggers,
        funding_events_applied=funding_applied,
    )
