"""Multiclass temperature-scaling calibration and validation threshold selection."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.optimize import minimize_scalar


def _softmax(logits: np.ndarray) -> np.ndarray:
    shifted = logits - np.max(logits, axis=1, keepdims=True)
    exp = np.exp(shifted)
    return exp / np.sum(exp, axis=1, keepdims=True)


def apply_temperature_scaling(proba: np.ndarray, temperature: float) -> np.ndarray:
    """Apply scalar temperature scaling to class probabilities (preserving argmax order)."""
    if temperature <= 0.0:
        raise ValueError(f"temperature must be > 0, got {temperature}")
    clipped = np.clip(proba.astype(np.float64), 1e-12, 1.0)
    log_p = np.log(clipped)
    return _softmax(log_p / temperature)


def multiclass_log_loss(y_true: np.ndarray, proba: np.ndarray) -> float:
    """Compute exact multiclass cross-entropy log-loss."""
    clipped = np.clip(proba, 1e-12, 1.0)
    idx = np.arange(len(y_true))
    return float(-np.mean(np.log(clipped[idx, y_true])))


def multiclass_brier_score(y_true: np.ndarray, proba: np.ndarray) -> float:
    """Compute multiclass Brier score (mean squared error across probability vector)."""
    one_hot = np.zeros_like(proba, dtype=np.float64)
    one_hot[np.arange(len(y_true)), y_true] = 1.0
    return float(np.mean(np.sum((proba - one_hot) ** 2, axis=1)))


@dataclass(frozen=True)
class CalibrationResult:
    temperature: float
    log_loss_before: float
    log_loss_after: float
    brier_before: float
    brier_after: float


def fit_temperature_scaling(y_val: np.ndarray, proba_val: np.ndarray) -> CalibrationResult:
    """Fit single scalar temperature `T > 0` minimizing validation NLL (log-loss)."""
    log_loss_before = multiclass_log_loss(y_val, proba_val)
    brier_before = multiclass_brier_score(y_val, proba_val)

    clipped = np.clip(proba_val.astype(np.float64), 1e-12, 1.0)
    log_p = np.log(clipped)

    def _objective(temp: float) -> float:
        scaled = _softmax(log_p / temp)
        return multiclass_log_loss(y_val, scaled)

    opt = minimize_scalar(_objective, bounds=(0.2, 5.0), method="bounded")
    best_t = float(opt.x)
    calibrated = _softmax(log_p / best_t)
    return CalibrationResult(
        temperature=best_t,
        log_loss_before=log_loss_before,
        log_loss_after=multiclass_log_loss(y_val, calibrated),
        brier_before=brier_before,
        brier_after=multiclass_brier_score(y_val, calibrated),
    )


@dataclass(frozen=True)
class ThresholdSelection:
    selected_threshold: float
    default_threshold: float
    val_trades: int
    val_precision: float
    val_proxy_expectancy_bps: float
    grid_summary: list[dict[str, float | int]]
    is_fallback: bool = False


def select_probability_threshold(
    y_val: np.ndarray,
    proba_val: np.ndarray,
    *,
    expected_win_bps: float,
    expected_loss_bps: float,
    cost_bps: float,
    default_threshold: float = 0.58,
    min_val_trades: int = 50,
    grid: tuple[float, ...] = (0.55, 0.57, 0.59, 0.61, 0.63, 0.65, 0.68, 0.70),
) -> ThresholdSelection:
    """Choose optimal probability threshold strictly on the validation split.

    For 3-class direction probabilities `[P_flat, P_long, P_short]`, triggers
    long if `P_long >= thr` and `P_long > P_short`, short symmetrically.
    Falls back to `default_threshold` if no threshold yields `>= min_val_trades`.
    """
    summary: list[dict[str, float | int]] = []
    best_thr: float | None = None
    best_exp = -1e18
    best_trades = 0
    best_prec = 0.0

    for thr in grid:
        p_long = proba_val[:, 1]
        p_short = proba_val[:, 2]
        pred_long = (p_long >= thr) & (p_long > p_short)
        pred_short = (p_short >= thr) & (p_short > p_long)
        triggered = pred_long | pred_short
        trades = int(np.sum(triggered))
        if trades == 0:
            summary.append(
                {
                    "threshold": thr,
                    "trades": 0,
                    "precision": 0.0,
                    "proxy_expectancy_bps": 0.0,
                }
            )
            continue

        wins = int(np.sum(pred_long & (y_val == 1)) + np.sum(pred_short & (y_val == 2)))
        precision = wins / trades
        proxy_exp = precision * expected_win_bps - (1.0 - precision) * expected_loss_bps - cost_bps
        summary.append(
            {
                "threshold": thr,
                "trades": trades,
                "precision": round(precision, 4),
                "proxy_expectancy_bps": round(proxy_exp, 3),
            }
        )
        if trades >= min_val_trades and proxy_exp > best_exp:
            best_exp = proxy_exp
            best_thr = thr
            best_trades = trades
            best_prec = precision

    if best_thr is None:
        fallback_row = next((r for r in summary if r["threshold"] == default_threshold), None)
        return ThresholdSelection(
            selected_threshold=default_threshold,
            default_threshold=default_threshold,
            val_trades=int(fallback_row["trades"]) if fallback_row else 0,
            val_precision=float(fallback_row["precision"]) if fallback_row else 0.0,
            val_proxy_expectancy_bps=(
                float(fallback_row["proxy_expectancy_bps"]) if fallback_row else 0.0
            ),
            grid_summary=summary,
            is_fallback=True,
        )

    return ThresholdSelection(
        selected_threshold=best_thr,
        default_threshold=default_threshold,
        val_trades=best_trades,
        val_precision=best_prec,
        val_proxy_expectancy_bps=best_exp,
        grid_summary=summary,
        is_fallback=False,
    )
