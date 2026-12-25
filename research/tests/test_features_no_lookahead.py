"""Anti look-ahead bias tests for IncrementalFeatureEngine (docs/FEATURE_SPEC.md)."""

import math
import random

from scalper_research.backtest.features import (
    FEATURE_NAMES,
    BarInput,
    IncrementalFeatureEngine,
)


def _make_bars(n: int, seed: int = 42) -> list[BarInput]:
    rng = random.Random(seed)
    price = 50_000.0
    base_ts = 1_756_684_800_000  # 2026-09-01 00:00 UTC approx
    bars: list[BarInput] = []
    for i in range(n):
        move = rng.uniform(-120.0, 125.0)
        o = price
        c = max(100.0, price + move)
        h = max(o, c) + rng.uniform(5.0, 80.0)
        low = min(o, c) - rng.uniform(5.0, 80.0)
        vol = rng.uniform(10.0, 200.0)
        tbuy = vol * rng.uniform(0.2, 0.8)
        ts = base_ts + i * 60_000
        funding = 0.0001 * math.sin(i / 480.0) if i % 480 == 0 else None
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
                funding_rate_event=funding,
            )
        )
        price = c
    return bars


def test_mutating_future_bars_never_changes_past_features() -> None:
    original = _make_bars(160, seed=7)
    pivot = 100

    mutated = list(original)
    for i in range(pivot + 1, len(mutated)):
        b = mutated[i]
        mutated[i] = BarInput(
            exchange_ts_ms=b.exchange_ts_ms,
            close_ts_ms=b.close_ts_ms,
            open=b.open * 3.0,
            high=b.high * 5.0,
            low=b.low * 0.2,
            close=b.close * 4.0,
            volume=b.volume * 50.0,
            taker_buy_volume=b.volume * 49.0,
            funding_rate_event=-0.05 if i % 10 == 0 else None,
        )

    eng_orig = IncrementalFeatureEngine()
    eng_mut = IncrementalFeatureEngine()

    out_orig = [eng_orig.update(b) for b in original]
    out_mut = [eng_mut.update(b) for b in mutated]

    assert tuple(out_orig[-1].keys()) == FEATURE_NAMES
    for t in range(pivot + 1):
        for name in FEATURE_NAMES:
            assert out_orig[t][name] == out_mut[t][name], f"look-ahead at t={t} feature={name}"
            assert math.isfinite(out_orig[t][name]), f"non-finite feature {name} at t={t}"
