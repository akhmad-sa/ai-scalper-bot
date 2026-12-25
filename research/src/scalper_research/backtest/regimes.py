"""Objective 4-regime classifier, walk-forward splitter with purge/embargo, and holdout guard."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

import polars as pl

RegimeLabel = Literal["bull_trending", "liquidation_crash", "sideways", "high_volatility_news"]

RESEARCH_START_UTC = datetime(2026, 9, 1, 0, 0, tzinfo=UTC)
HOLDOUT_START_UTC = datetime(2026, 11, 13, 0, 0, tzinfo=UTC)
HOLDOUT_END_UTC = datetime(2026, 11, 30, 23, 59, 59, tzinfo=UTC)

HOLDOUT_START_MS = int(HOLDOUT_START_UTC.timestamp() * 1000)


class HoldoutViolationError(PermissionError):
    """Raised when P3/P4 code attempts to read or evaluate the locked P5 final holdout."""


def enforce_holdout_guard(
    df: pl.DataFrame,
    *,
    holdout_start_ms: int = HOLDOUT_START_MS,
    allow_holdout: bool = False,
) -> pl.DataFrame:
    """Reject or filter rows belonging to the locked final holdout."""
    if df.is_empty():
        return df
    max_ts = int(df["exchange_ts_ms"].max())  # type: ignore[arg-type]
    if not allow_holdout and max_ts >= holdout_start_ms:
        raise HoldoutViolationError(
            f"holdout violation: dataset contains timestamp {max_ts} >= "
            f"holdout_start_ms {holdout_start_ms} (locked until P5)"
        )
    return df


def slice_research_pool(
    df: pl.DataFrame,
    *,
    holdout_start_ms: int = HOLDOUT_START_MS,
) -> pl.DataFrame:
    """Keep strictly rows before `holdout_start_ms` so the final holdout stays untouched."""
    return df.filter(pl.col("exchange_ts_ms") < holdout_start_ms).sort("exchange_ts_ms")


@dataclass(frozen=True)
class WalkForwardWindow:
    """Index bounds (half-open `[start, end)`) for one purged/embargoed walk-forward window."""

    window_id: int
    is_start: int
    is_end: int
    oos_start: int
    oos_end: int
    purge_bars: int
    embargo_bars: int
    start_ts_ms: int
    end_ts_ms: int
    regime: RegimeLabel


def compute_window_stats(closes: list[float]) -> tuple[float, float, float]:
    """Return (total_return, realized_vol_ann, max_intra_drawdown) for a bar slice."""
    if len(closes) < 2 or closes[0] <= 0.0:
        return 0.0, 0.0, 0.0
    total_ret = (closes[-1] - closes[0]) / closes[0]

    log_rets: list[float] = []
    peak = closes[0]
    max_dd = 0.0
    for i in range(1, len(closes)):
        prev_c = closes[i - 1]
        cur_c = closes[i]
        if prev_c > 0.0 and cur_c > 0.0:
            log_rets.append(math.log(cur_c / prev_c))
        if cur_c > peak:
            peak = cur_c
        if peak > 0.0:
            dd = (peak - cur_c) / peak
            if dd > max_dd:
                max_dd = dd

    if len(log_rets) < 2:
        return total_ret, 0.0, max_dd
    mean_r = sum(log_rets) / len(log_rets)
    var_r = sum((r - mean_r) ** 2 for r in log_rets) / len(log_rets)
    vol_ann = math.sqrt(var_r) * math.sqrt(525_600.0)
    return total_ret, vol_ann, max_dd


def classify_regime(
    total_ret: float,
    realized_vol: float,
    max_dd: float,
    *,
    median_vol: float,
    high_vol_threshold: float,
) -> RegimeLabel:
    """Objectively label an OOS window into one of the four DRP 4.2 regimes."""
    if total_ret <= -0.04 or (max_dd >= 0.07 and total_ret < 0.0):
        return "liquidation_crash"
    if realized_vol >= high_vol_threshold and abs(total_ret) < 0.06:
        return "high_volatility_news"
    if total_ret >= 0.03:
        return "bull_trending"
    if realized_vol >= max(median_vol * 1.25, high_vol_threshold * 0.9):
        return "high_volatility_news"
    return "sideways"


def build_walk_forward_windows(
    timestamps_ms: list[int],
    closes: list[float],
    *,
    is_bars: int = 14 * 1440,
    purge_bars: int = 15,
    embargo_bars: int = 60,
    oos_bars: int = 7 * 1440,
    step_bars: int = 7 * 1440,
) -> list[WalkForwardWindow]:
    """Generate rolling purged & embargoed walk-forward windows with regime labels."""
    if len(timestamps_ms) != len(closes):
        raise ValueError("timestamps_ms and closes must have equal length")
    if is_bars < 1 or oos_bars < 1 or step_bars < 1:
        raise ValueError("is_bars, oos_bars, and step_bars must be >= 1")
    if purge_bars < 0 or embargo_bars < 0:
        raise ValueError("purge_bars and embargo_bars must be >= 0")

    n = len(closes)
    raw_bounds: list[tuple[int, int, int, int]] = []
    is_start = 0
    while True:
        is_end = is_start + is_bars
        oos_start = is_end + purge_bars + embargo_bars
        oos_end = oos_start + oos_bars
        if oos_end > n:
            break
        raw_bounds.append((is_start, is_end, oos_start, oos_end))
        is_start += step_bars

    if not raw_bounds:
        return []

    stats = [compute_window_stats(closes[os_:oe]) for (_, _, os_, oe) in raw_bounds]
    vols = sorted(s[1] for s in stats)
    median_vol = vols[len(vols) // 2]
    q75_idx = min(len(vols) - 1, int(len(vols) * 0.75))
    high_vol_threshold = max(vols[q75_idx], median_vol * 1.15)

    windows: list[WalkForwardWindow] = []
    for idx, ((is_s, is_e, oos_s, oos_e), (ret, vol, dd)) in enumerate(
        zip(raw_bounds, stats, strict=True), start=1
    ):
        label = classify_regime(
            ret,
            vol,
            dd,
            median_vol=median_vol,
            high_vol_threshold=high_vol_threshold,
        )
        windows.append(
            WalkForwardWindow(
                window_id=idx,
                is_start=is_s,
                is_end=is_e,
                oos_start=oos_s,
                oos_end=oos_e,
                purge_bars=purge_bars,
                embargo_bars=embargo_bars,
                start_ts_ms=timestamps_ms[oos_s],
                end_ts_ms=timestamps_ms[oos_e - 1],
                regime=label,
            )
        )
    return windows
