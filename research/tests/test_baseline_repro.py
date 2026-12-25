"""Determinism test for the rule-based baseline backtest."""

import math
from pathlib import Path

from scalper_research import load_app_config
from scalper_research.backtest.baseline import build_baseline_signal_fn
from scalper_research.backtest.engine import BacktestParams, run_event_driven_backtest
from scalper_research.backtest.features import BarInput, IncrementalFeatureEngine
from scalper_research.backtest.metrics import compute_metrics

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


def _synthetic_bars(n: int = 300) -> list[BarInput]:
    bars: list[BarInput] = []
    base_ts = 1_756_684_800_000
    price = 50_000.0
    for i in range(n):
        drift = 25.0 * math.sin(i / 18.0) + 4.0
        o = price
        c = o + drift
        h = max(o, c) + 15.0
        low = min(o, c) - 15.0
        vol = 50.0 + 30.0 * abs(math.cos(i / 9.0))
        tbuy = vol * (0.7 if drift > 0 else 0.3)
        ts = base_ts + i * 60_000
        bars.append(
            BarInput(
                exchange_ts_ms=ts,
                close_ts_ms=ts + 59_999,
                open=o,
                high=h,
                low=low,
                close=c,
                volume=vol,
                taker_buy_volume=tbuy,
            )
        )
        price = c
    return bars


def test_baseline_backtest_is_bit_for_bit_reproducible() -> None:
    cfg = load_app_config(CONFIG_DIR)
    bars = _synthetic_bars(300)
    params = BacktestParams.from_configs(cfg.strategies, cfg.risk, max_notional_usd=1000.0)
    sig_fn = build_baseline_signal_fn(cfg.strategies, mode="auto")

    runs = []
    for _ in range(2):
        eng = IncrementalFeatureEngine.from_strategies_config(cfg.strategies)
        feats = [eng.update(b) for b in bars]
        res = run_event_driven_backtest(
            symbol="BTCUSDT",
            bars=bars,
            features=feats,
            funding_events=[],
            signal_fn=sig_fn,
            params=params,
        )
        runs.append(
            compute_metrics(
                symbol="BTCUSDT",
                trades=res.trades,
                equity_curve=res.equity_curve,
                initial_equity_usd=params.initial_equity_usd,
                missed_fills=res.missed_fills,
            ).to_dict()
        )

    assert runs[0] == runs[1]
    assert runs[0]["trade_count"] > 0
