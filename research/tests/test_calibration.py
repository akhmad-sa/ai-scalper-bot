"""Unit tests for temperature scaling calibration and threshold selection."""

import numpy as np

from scalper_research.training.calibration import (
    apply_temperature_scaling,
    fit_temperature_scaling,
    select_probability_threshold,
)


def test_temperature_scaling_improves_overconfident_logloss() -> None:
    rng = np.random.default_rng(123)
    n = 300
    y = rng.integers(0, 3, size=n)
    # Construct deliberately overconfident probabilities.
    logits = rng.normal(0.0, 1.0, size=(n, 3))
    logits[np.arange(n), y] += 1.0
    logits *= 3.0  # overconfident!
    logits -= logits.max(axis=1, keepdims=True)
    proba = np.exp(logits) / np.exp(logits).sum(axis=1, keepdims=True)

    cal = fit_temperature_scaling(y, proba)
    assert cal.temperature > 1.0
    assert cal.log_loss_after <= cal.log_loss_before

    scaled = apply_temperature_scaling(proba, cal.temperature)
    assert np.allclose(scaled.sum(axis=1), 1.0, atol=1e-9)
    assert np.array_equal(np.argmax(scaled, axis=1), np.argmax(proba, axis=1))


def test_threshold_selection_picks_highest_expectancy_with_min_trades() -> None:
    y_val = np.array([1] * 25 + [0] * 25 + [2] * 25)
    proba = np.zeros((75, 3), dtype=np.float64)
    proba[:25] = [0.10, 0.80, 0.10]  # strong true longs
    proba[25:50] = [0.40, 0.50, 0.10]  # weak false longs
    proba[50:] = [0.10, 0.10, 0.80]  # strong true shorts

    sel = select_probability_threshold(
        y_val,
        proba,
        expected_win_bps=30.0,
        expected_loss_bps=18.0,
        cost_bps=12.0,
        min_val_trades=20,
    )
    assert sel.selected_threshold >= 0.55
    assert sel.val_precision == 1.0
    assert sel.val_proxy_expectancy_bps > 0.0
