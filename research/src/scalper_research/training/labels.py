"""Cost-aware triple-barrier labeling for Trend/Reversal and Regime Detector labels.

All labels look strictly forward ONLY inside the target window `[t+1 .. t+horizon]`
for supervised target construction (never used as features!). Callers must apply
purge + embargo >= max_hold_bars between train, validation, and OOS splits.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

# Stationary, scale-invariant feature subset from docs/FEATURE_SPEC.md (v1.0).
# Excludes raw price-level columns (ema_*, vwap, bb_upper/lower, cvd, atr)
# so models generalize across price levels and across BTCUSDT / ETHUSDT.
MODEL_FEATURE_NAMES: tuple[str, ...] = (
    "ema_spread_norm",
    "vwap_slope",
    "adx",
    "roc",
    "vol_spike_ratio",
    "obi",
    "cvd_slope",
    "oi_pct_change",
    "bb_pct_b",
    "price_zscore",
    "rsi",
    "rsi_div_signal",
    "cvd_div_signal",
    "wick_upper_ratio",
    "wick_lower_ratio",
    "exhaustion_wick_score",
    "absorption_score",
    "funding_rate",
    "funding_zscore",
    "atr_bps",
)

DIRECTION_CLASSES: tuple[str, ...] = ("flat", "long", "short")
REGIME_CLASSES: tuple[str, ...] = ("extreme_volatility", "trending", "ranging")


@dataclass(frozen=True)
class BarrierConfig:
    """Parameters defining fee- and slippage-aware triple-barrier targets."""

    entry_fee_bps: float
    exit_fee_bps: float
    est_slippage_bps: float
    tp_atr_mult: float
    sl_atr_mult: float
    tp_cost_mult: float = 2.5
    sl_cost_mult: float = 1.5
    max_hold_bars: int = 30

    @property
    def round_trip_cost_bps(self) -> float:
        return self.entry_fee_bps + self.exit_fee_bps + self.est_slippage_bps


def _first_barrier_outcome(
    entry_price: float,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    start_idx: int,
    end_idx: int,
    tp_dist: float,
    sl_dist: float,
    cost_rate: float,
    side: int,
) -> tuple[bool, float]:
    """Check whether `side` (+1 long, -1 short) hits TP before SL with positive net return.

    Conservative tie-break: if both TP and SL are touched inside the same bar,
    SL is assumed to trigger first.
    """
    if side == 1:
        tp_price = entry_price + tp_dist
        sl_price = entry_price - sl_dist
        for j in range(start_idx, end_idx):
            if lows[j] <= sl_price:
                return False, -sl_dist / entry_price - cost_rate
            if highs[j] >= tp_price:
                net = tp_dist / entry_price - cost_rate
                return net > 0.0, net
        gross = (closes[end_idx - 1] - entry_price) / entry_price
        return False, gross - cost_rate

    tp_price = entry_price - tp_dist
    sl_price = entry_price + sl_dist
    for j in range(start_idx, end_idx):
        if highs[j] >= sl_price:
            return False, -sl_dist / entry_price - cost_rate
        if lows[j] <= tp_price:
            net = tp_dist / entry_price - cost_rate
            return net > 0.0, net
    gross = (entry_price - closes[end_idx - 1]) / entry_price
    return False, gross - cost_rate


def compute_triple_barrier_labels(
    opens: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    atrs: np.ndarray,
    cfg: BarrierConfig,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return `(labels, tp_dists, sl_dists)` aligned with bar close index `t`.

    Entry assumption: signal at close of bar `t` enters at `opens[t + 1]`
    (matching backtester `order_latency_bars = 1`).
    Labels: `0=flat`, `1=long`, `2=short`, `-1=unlabeled tail`.
    """
    n = len(closes)
    labels = np.full(n, -1, dtype=np.int64)
    tp_dists = np.zeros(n, dtype=np.float64)
    sl_dists = np.zeros(n, dtype=np.float64)

    cost_rate = cfg.round_trip_cost_bps / 10_000.0
    max_t = n - cfg.max_hold_bars - 1
    if max_t <= 0:
        return labels, tp_dists, sl_dists

    for t in range(max_t):
        entry_idx = t + 1
        entry_price = float(opens[entry_idx])
        atr = float(atrs[t])
        if entry_price <= 0.0 or not math.isfinite(atr) or atr <= 0.0:
            labels[t] = 0
            continue

        tp_dist = max(cfg.tp_atr_mult * atr, entry_price * cost_rate * cfg.tp_cost_mult)
        sl_dist = max(cfg.sl_atr_mult * atr, entry_price * cost_rate * cfg.sl_cost_mult)
        tp_dists[t] = tp_dist
        sl_dists[t] = sl_dist

        end_idx = entry_idx + cfg.max_hold_bars
        long_ok, long_net = _first_barrier_outcome(
            entry_price, highs, lows, closes, entry_idx, end_idx, tp_dist, sl_dist, cost_rate, 1
        )
        short_ok, short_net = _first_barrier_outcome(
            entry_price, highs, lows, closes, entry_idx, end_idx, tp_dist, sl_dist, cost_rate, -1
        )

        if long_ok and not short_ok:
            labels[t] = 1
        elif short_ok and not long_ok:
            labels[t] = 2
        elif long_ok and short_ok:
            labels[t] = 1 if long_net >= short_net else 2
        else:
            labels[t] = 0

    return labels, tp_dists, sl_dists


def compute_regime_metrics(
    closes: np.ndarray,
    *,
    horizon_bars: int = 30,
) -> tuple[np.ndarray, np.ndarray]:
    """Compute forward `(realized_vol, abs_efficiency)` arrays for regime labeling.

    Tail entries `[n - horizon_bars : n]` are set to `NaN` so they are excluded.
    """
    n = len(closes)
    vol = np.full(n, np.nan, dtype=np.float64)
    eff = np.full(n, np.nan, dtype=np.float64)
    if n <= horizon_bars + 1:
        return vol, eff

    log_rets = np.diff(np.log(np.maximum(closes, 1e-12)))
    for t in range(n - horizon_bars):
        window = log_rets[t : t + horizon_bars]
        std = float(np.std(window))
        vol[t] = std
        total_move = abs(float(np.sum(window)))
        path_len = float(np.sum(np.abs(window)))
        eff[t] = (total_move / path_len) if path_len > 1e-12 else 0.0
    return vol, eff


def label_regimes_from_thresholds(
    realized_vol: np.ndarray,
    efficiency: np.ndarray,
    *,
    extreme_vol_threshold: float,
    trend_eff_threshold: float,
) -> np.ndarray:
    """Apply train-fitted thresholds to produce regime labels (0=ext_vol, 1=trend, 2=range)."""
    n = len(realized_vol)
    labels = np.full(n, -1, dtype=np.int64)
    for t in range(n):
        v = realized_vol[t]
        e = efficiency[t]
        if not (math.isfinite(v) and math.isfinite(e)):
            continue
        if v >= extreme_vol_threshold:
            labels[t] = 0
        elif e >= trend_eff_threshold:
            labels[t] = 1
        else:
            labels[t] = 2
    return labels


def fit_regime_thresholds(
    realized_vol: np.ndarray,
    efficiency: np.ndarray,
    *,
    extreme_vol_quantile: float = 0.90,
    trend_eff_quantile: float = 0.60,
) -> tuple[float, float]:
    """Fit regime thresholds strictly on the training slice (never val/OOS/holdout)."""
    valid_mask = np.isfinite(realized_vol) & np.isfinite(efficiency)
    if not np.any(valid_mask):
        raise ValueError("no finite regime metric samples in training slice")
    vol_thr = float(np.quantile(realized_vol[valid_mask], extreme_vol_quantile))
    non_extreme = valid_mask & (realized_vol < vol_thr)
    eff_pool = efficiency[non_extreme] if np.any(non_extreme) else efficiency[valid_mask]
    eff_thr = float(np.quantile(eff_pool, trend_eff_quantile))
    return vol_thr, eff_thr
