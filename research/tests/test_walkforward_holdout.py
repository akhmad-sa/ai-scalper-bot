"""Tests for walk-forward purge/embargo, 4-regime classification, and holdout lock."""

import polars as pl
import pytest

from scalper_research.backtest.regimes import (
    HOLDOUT_START_MS,
    HoldoutViolationError,
    build_walk_forward_windows,
    classify_regime,
    enforce_holdout_guard,
    slice_research_pool,
)


def test_holdout_guard_blocks_locked_timestamps() -> None:
    df = pl.DataFrame({"exchange_ts_ms": [HOLDOUT_START_MS - 60_000, HOLDOUT_START_MS]})
    with pytest.raises(HoldoutViolationError, match="locked until P5"):
        enforce_holdout_guard(df, allow_holdout=False)

    filtered = slice_research_pool(df)
    assert filtered.height == 1
    assert enforce_holdout_guard(filtered, allow_holdout=False).height == 1


def test_walk_forward_enforces_purge_and_embargo_without_overlap() -> None:
    n = 1000
    ts = [1_756_684_800_000 + i * 60_000 for i in range(n)]
    closes = [100.0 + i * 0.01 for i in range(n)]

    windows = build_walk_forward_windows(
        ts,
        closes,
        is_bars=200,
        purge_bars=15,
        embargo_bars=60,
        oos_bars=100,
        step_bars=100,
    )
    assert len(windows) >= 5
    for w in windows:
        assert w.oos_start - w.is_end == 75
        assert w.oos_end <= n
    for prev_w, cur_w in zip(windows, windows[1:], strict=False):
        assert cur_w.oos_start >= prev_w.oos_end


def test_regime_classifier_covers_all_four_drp_regimes() -> None:
    assert (
        classify_regime(0.05, 0.5, 0.02, median_vol=0.5, high_vol_threshold=1.0) == "bull_trending"
    )
    assert (
        classify_regime(-0.06, 1.2, 0.09, median_vol=0.5, high_vol_threshold=1.0)
        == "liquidation_crash"
    )
    assert classify_regime(0.005, 0.4, 0.01, median_vol=0.5, high_vol_threshold=1.0) == "sideways"
    assert (
        classify_regime(0.01, 1.3, 0.04, median_vol=0.5, high_vol_threshold=1.0)
        == "high_volatility_news"
    )
