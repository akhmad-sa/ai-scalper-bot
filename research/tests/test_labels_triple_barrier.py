"""Unit tests for cost-aware triple-barrier and regime labeling."""

import numpy as np

from scalper_research.training.labels import (
    BarrierConfig,
    compute_regime_metrics,
    compute_triple_barrier_labels,
    fit_regime_thresholds,
    label_regimes_from_thresholds,
)


def test_triple_barrier_respects_fee_and_sl_tie_break() -> None:
    cfg = BarrierConfig(
        entry_fee_bps=5.0,
        exit_fee_bps=5.0,
        est_slippage_bps=2.0,  # round trip = 12 bps
        tp_atr_mult=2.0,
        sl_atr_mult=1.0,
        tp_cost_mult=2.5,  # min TP = 30 bps
        sl_cost_mult=1.5,  # min SL = 18 bps
        max_hold_bars=5,
    )
    # 10 bars starting at 1000.0; ATR = 0.5 (tiny, so cost floor dominates: TP=3.0, SL=1.8).
    n = 10
    opens = np.full(n, 1000.0)
    highs = np.full(n, 1000.5)
    lows = np.full(n, 999.5)
    closes = np.full(n, 1000.0)
    atrs = np.full(n, 0.5)

    # Bar 2 hits long TP (1003.5 >= 1003.0) without hitting SL -> label[0] = 1 (long).
    highs[2] = 1003.5
    # Bar 3 hits BOTH TP and SL -> for idx 2 (entry at bar 3), conservative SL wins (label=0).
    highs[3] = 1004.0
    lows[3] = 997.0

    labels, tp_d, sl_d = compute_triple_barrier_labels(opens, highs, lows, closes, atrs, cfg)
    assert abs(tp_d[0] - 3.0) < 1e-9
    assert abs(sl_d[0] - 1.8) < 1e-9
    assert labels[0] == 1  # clean long TP before SL
    assert labels[2] == 0  # both hit on entry bar 3 -> conservative flat/SL
    assert labels[-1] == -1  # unlabeled tail


def test_regime_thresholds_fit_and_label() -> None:
    rng = np.random.default_rng(7)
    closes = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.001, size=200)))
    vol, eff = compute_regime_metrics(closes, horizon_bars=15)
    v_thr, e_thr = fit_regime_thresholds(vol[:100], eff[:100])
    labels = label_regimes_from_thresholds(
        vol, eff, extreme_vol_threshold=v_thr, trend_eff_threshold=e_thr
    )
    assert set(np.unique(labels[labels >= 0])).issubset({0, 1, 2})
    assert np.all(labels[-15:] == -1)
