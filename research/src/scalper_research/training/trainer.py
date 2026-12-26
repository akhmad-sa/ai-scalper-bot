"""LightGBM trainer helpers for Trend, Reversal, and Market Regime Detector."""

from __future__ import annotations

from dataclasses import dataclass

import lightgbm as lgb
import numpy as np

from scalper_research.training.calibration import (
    CalibrationResult,
    ThresholdSelection,
    apply_temperature_scaling,
    fit_temperature_scaling,
    select_probability_threshold,
)


@dataclass(frozen=True)
class ChronologicalSplit:
    train_end: int
    val_start: int
    val_end: int


def split_train_val_purged(
    n_samples: int,
    *,
    train_fraction: float = 0.75,
    purge_bars: int = 30,
    embargo_bars: int = 60,
) -> ChronologicalSplit:
    """Split an IS array into train / purge+embargo / validation chronologically."""
    gap = purge_bars + embargo_bars
    if n_samples <= gap + 20:
        raise ValueError(f"not enough samples ({n_samples}) for purged train/val split (gap={gap})")
    train_end = int(n_samples * train_fraction)
    val_start = train_end + gap
    if val_start >= n_samples - 10:
        train_end = max(10, (n_samples - gap) // 2)
        val_start = train_end + gap
    return ChronologicalSplit(train_end=train_end, val_start=val_start, val_end=n_samples)


def fit_lgbm_multiclass(
    x_train: np.ndarray,
    y_train: np.ndarray,
    *,
    x_val: np.ndarray | None = None,
    y_val: np.ndarray | None = None,
    num_class: int = 3,
    seed: int = 42,
    n_estimators: int = 250,
    learning_rate: float = 0.05,
    num_leaves: int = 31,
) -> lgb.LGBMClassifier:
    """Train a regularized multiclass LightGBM classifier with deterministic seed."""
    model = lgb.LGBMClassifier(
        objective="multiclass",
        num_class=num_class,
        n_estimators=n_estimators,
        learning_rate=learning_rate,
        num_leaves=num_leaves,
        min_child_samples=40,
        subsample=0.8,
        subsample_freq=1,
        colsample_bytree=0.8,
        reg_alpha=1.0,
        reg_lambda=2.0,
        random_state=seed,
        n_jobs=1,
        verbose=-1,
    )
    if x_val is not None and y_val is not None and len(y_val) > 0:
        model.fit(
            x_train,
            y_train,
            eval_set=[(x_val, y_val)],
            callbacks=[lgb.early_stopping(stopping_rounds=25, verbose=False)],
        )
    else:
        model.fit(x_train, y_train)
    return model


@dataclass(frozen=True)
class TrainedBundle:
    model: lgb.LGBMClassifier
    calibration: CalibrationResult
    threshold: ThresholdSelection | None


def train_and_calibrate_bundle(
    x_train: np.ndarray,
    y_train: np.ndarray,
    x_val: np.ndarray,
    y_val: np.ndarray,
    *,
    expected_win_bps: float | None = None,
    expected_loss_bps: float | None = None,
    cost_bps: float | None = None,
    default_threshold: float = 0.58,
    seed: int = 42,
    n_estimators: int = 250,
) -> TrainedBundle:
    """Fit LightGBM on train split, calibrate temperature & choose threshold ONLY on val."""
    model = fit_lgbm_multiclass(
        x_train,
        y_train,
        x_val=x_val,
        y_val=y_val,
        seed=seed,
        n_estimators=n_estimators,
    )
    raw_val_proba = np.asarray(model.predict_proba(x_val), dtype=np.float64)
    cal = fit_temperature_scaling(y_val, raw_val_proba)
    cal_val_proba = apply_temperature_scaling(raw_val_proba, cal.temperature)

    thr_sel: ThresholdSelection | None = None
    if expected_win_bps is not None and expected_loss_bps is not None and cost_bps is not None:
        thr_sel = select_probability_threshold(
            y_val,
            cal_val_proba,
            expected_win_bps=expected_win_bps,
            expected_loss_bps=expected_loss_bps,
            cost_bps=cost_bps,
            default_threshold=default_threshold,
        )

    return TrainedBundle(model=model, calibration=cal, threshold=thr_sel)
