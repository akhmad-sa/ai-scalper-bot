"""Manual reconciliation tests for Maker/Taker fees, dynamic funding, queue, and latency."""

from scalper_research.backtest.engine import (
    BacktestParams,
    EntrySignal,
    FundingEvent,
    calc_fee_usd,
    calc_funding_cashflow_usd,
    run_event_driven_backtest,
)
from scalper_research.backtest.features import BarInput
from scalper_research.backtest.metrics import compute_metrics


def _bar(
    i: int, o: float, h: float, low: float, c: float, vol: float = 100.0, tbuy: float = 50.0
) -> BarInput:
    ts = 1_756_684_800_000 + i * 60_000
    return BarInput(
        exchange_ts_ms=ts,
        close_ts_ms=ts + 59_999,
        open=o,
        high=h,
        low=low,
        close=c,
        volume=vol,
        taker_buy_volume=tbuy,
    )


def _dummy_feats(n: int) -> list[dict[str, float]]:
    return [{"atr": 10.0, "atr_bps": 10.0} for _ in range(n)]


def test_manual_taker_fee_and_funding_reconciliation() -> None:
    """Hand-calculated check:
    - Equity = $10,000, risk_per_trade = 0.25% = $25, stop = $100 -> qty = 0.25 BTC
    - Entry at bar 1 open = $100,000 (notional = $25,000; cap = $50,000)
    - Zero slippage (base_spread=0, impact=0, vol=0)
    - Taker fee = 5 bps (0.0005) per side -> entry fee = $12.50, exit fee = $12.50
    - Funding at bar 2 = +0.0001 -> long pays 25,000 * 0.0001 = -$2.50
    - Exit at bar 3 close (max_hold=2) = $100,200 -> gross PnL = 0.25 * $200 = +$50.00
    - Expected net PnL = 50.00 - 25.00 - 2.50 = +$22.50
    - Expected final equity = $10,022.50
    """
    bars = [
        _bar(0, 100_000, 100_010, 99_990, 100_000),  # signal emitted at close
        _bar(1, 100_000, 100_050, 99_950, 100_050),  # entry fills at open
        _bar(2, 100_000, 100_100, 99_980, 100_100),  # funding settles here
        _bar(3, 100_100, 100_220, 100_080, 100_200),  # max_hold=2 exits at close
    ]
    funding = [FundingEvent(ts_ms=bars[2].exchange_ts_ms + 1_000, rate=0.0001, interval_hours=8)]
    params = BacktestParams(
        initial_equity_usd=10_000.0,
        max_notional_usd=50_000.0,
        maker_bps=2.0,
        taker_bps=5.0,
        bnb_discount_enabled=False,
        risk_per_trade_pct=0.25,
        base_spread_bps=0.0,
        impact_coeff=0.0,
        vol_slippage_coeff=0.0,
        order_latency_bars=1,
    )

    def sig_fn(idx: int, _b: BarInput, _f: dict[str, float]) -> EntrySignal | None:
        if idx == 0:
            return EntrySignal(
                side="long",
                strategy="trend",
                order_kind="taker",
                stop_distance_price=100.0,
                max_hold_bars=2,
            )
        return None

    res = run_event_driven_backtest(
        symbol="BTCUSDT",
        bars=bars,
        features=_dummy_feats(len(bars)),
        funding_events=funding,
        signal_fn=sig_fn,
        params=params,
    )
    assert len(res.trades) == 1
    tr = res.trades[0]
    assert res.funding_events_applied == 1
    assert abs(tr.qty - 0.25) < 1e-12
    assert abs(tr.entry_fee_usd - calc_fee_usd(25_000.0, 0.0005)) < 1e-12
    assert abs(tr.exit_fee_usd - (25_050.0 * 0.0005)) < 1e-12  # $12.525 at exit notional $25,050
    assert abs(tr.funding_usd - calc_funding_cashflow_usd("long", 100_000.0, 0.25, 0.0001)) < 1e-12
    assert abs(tr.gross_pnl_usd - 50.0) < 1e-12
    expected_net = 50.0 - (12.50 + 12.525) - 2.50
    assert abs(tr.net_pnl_usd - expected_net) < 1e-9
    assert abs(res.equity_curve[-1] - (10_000.0 + expected_net)) < 1e-9

    m = compute_metrics(
        symbol="BTCUSDT",
        trades=res.trades,
        equity_curve=res.equity_curve,
        initial_equity_usd=10_000.0,
    )
    assert m.trade_count == 1
    assert abs(m.total_fees_usd - 25.025) < 1e-9
    assert abs(m.fee_share_of_abs_gross_pnl - (25.025 / 50.0)) < 1e-9  # type: ignore[operator]


def test_dynamic_4h_funding_for_short_receives_positive_rate() -> None:
    """Short position receives positive funding rate on 4h intervals."""
    bars = [
        _bar(0, 1000, 1005, 995, 1000),
        _bar(1, 1000, 1005, 995, 1000),
        _bar(2, 1000, 1005, 995, 1000),
        _bar(3, 1000, 1005, 995, 1000),
    ]
    funding = [
        FundingEvent(ts_ms=bars[2].exchange_ts_ms + 100, rate=0.0002, interval_hours=4),
        FundingEvent(ts_ms=bars[3].exchange_ts_ms + 100, rate=0.0003, interval_hours=4),
    ]
    params = BacktestParams(
        initial_equity_usd=10_000.0,
        max_notional_usd=10_000.0,
        base_spread_bps=0.0,
        impact_coeff=0.0,
        vol_slippage_coeff=0.0,
        risk_per_trade_pct=1.0,
    )

    def sig_fn(idx: int, _b: BarInput, _f: dict[str, float]) -> EntrySignal | None:
        if idx == 0:
            return EntrySignal(
                side="short",
                strategy="trend",
                order_kind="taker",
                stop_distance_price=10.0,  # qty = 100 / 10 = 10 -> notional = 10,000
                max_hold_bars=5,
            )
        return None

    res = run_event_driven_backtest(
        symbol="ALTUSDT",
        bars=bars,
        features=_dummy_feats(len(bars)),
        funding_events=funding,
        signal_fn=sig_fn,
        params=params,
    )
    assert res.funding_events_applied == 2
    # Short receives 10,000 * (0.0002 + 0.0003) = +$5.00
    assert abs(res.trades[0].funding_usd - 5.0) < 1e-9


def test_post_only_queue_position_causes_missed_fill_when_not_crossed() -> None:
    bars = [
        _bar(0, 100, 101, 99, 100, vol=100.0, tbuy=50.0),  # queue_ahead = 0.5 * 100 = 50
        _bar(1, 100.5, 101, 100.0, 100.5, vol=40.0, tbuy=20.0),  # touch only, sell vol 20 < 50
        _bar(2, 100.5, 101, 100.0, 100.5, vol=30.0, tbuy=15.0),  # sell vol 15, rem 15 > 0 -> expire
    ]
    params = BacktestParams(queue_fraction=0.5, order_latency_bars=1)

    def sig_fn(idx: int, _b: BarInput, _f: dict[str, float]) -> EntrySignal | None:
        if idx == 0:
            return EntrySignal(
                side="long",
                strategy="reversal",
                order_kind="maker",
                stop_distance_price=2.0,
                limit_price=100.0,
                max_chase_bars=1,
            )
        return None

    res = run_event_driven_backtest(
        symbol="BTCUSDT",
        bars=bars,
        features=_dummy_feats(len(bars)),
        funding_events=[],
        signal_fn=sig_fn,
        params=params,
    )
    assert len(res.trades) == 0
    assert res.missed_fills == 1


def test_stress_2x_latency_and_slippage_worsens_fill() -> None:
    bars = [
        _bar(0, 100, 101, 99, 100),
        _bar(1, 100, 101, 99, 100),
        _bar(2, 102, 103, 101, 102),
        _bar(3, 102, 103, 101, 102),
    ]

    def sig_fn(idx: int, _b: BarInput, _f: dict[str, float]) -> EntrySignal | None:
        if idx == 0:
            return EntrySignal(
                side="long",
                strategy="trend",
                order_kind="taker",
                stop_distance_price=5.0,
                max_hold_bars=1,
            )
        return None

    p1 = BacktestParams(order_latency_bars=1, slippage_multiplier=1.0, latency_multiplier=1)
    p2 = BacktestParams(order_latency_bars=1, slippage_multiplier=2.0, latency_multiplier=2)
    r1 = run_event_driven_backtest(
        symbol="BTCUSDT",
        bars=bars,
        features=_dummy_feats(len(bars)),
        funding_events=[],
        signal_fn=sig_fn,
        params=p1,
    )
    r2 = run_event_driven_backtest(
        symbol="BTCUSDT",
        bars=bars,
        features=_dummy_feats(len(bars)),
        funding_events=[],
        signal_fn=sig_fn,
        params=p2,
    )
    assert r1.trades[0].entry_bar == 1
    assert r2.trades[0].entry_bar == 2  # 2x latency shifted entry bar
    assert r2.trades[0].entry_price > r1.trades[0].entry_price
