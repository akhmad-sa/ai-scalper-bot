"""End-to-end P4 pipeline: walk-forward LightGBM training, calibration, OOS eval, & ONNX export.

Strictly reads ONLY the research pool (`< 2026-11-13 UTC`). The final holdout
reserved for P5 is blocked by `enforce_holdout_guard(allow_holdout=False)`.
"""

from __future__ import annotations

import argparse
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from scalper_research import load_app_config
from scalper_research.backtest.engine import (
    BacktestParams,
    EntrySignal,
    FundingEvent,
    run_event_driven_backtest,
)
from scalper_research.backtest.features import BarInput, IncrementalFeatureEngine
from scalper_research.backtest.metrics import compute_metrics
from scalper_research.backtest.regimes import build_walk_forward_windows
from scalper_research.backtest.run_baseline import _build_bars_and_features, _load_symbol_data
from scalper_research.export.onnx_export import export_lightgbm_to_onnx
from scalper_research.training.calibration import apply_temperature_scaling
from scalper_research.training.labels import (
    DIRECTION_CLASSES,
    MODEL_FEATURE_NAMES,
    REGIME_CLASSES,
    BarrierConfig,
    compute_regime_metrics,
    compute_triple_barrier_labels,
    fit_regime_thresholds,
    label_regimes_from_thresholds,
)
from scalper_research.training.trainer import (
    split_train_val_purged,
    train_and_calibrate_bundle,
)

logger = logging.getLogger(__name__)


def _extract_arrays(
    bars: list[BarInput], features: list[dict[str, float]]
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    x = np.array(
        [[f[name] for name in MODEL_FEATURE_NAMES] for f in features],
        dtype=np.float32,
    )
    opens = np.array([b.open for b in bars], dtype=np.float64)
    highs = np.array([b.high for b in bars], dtype=np.float64)
    lows = np.array([b.low for b in bars], dtype=np.float64)
    closes = np.array([b.close for b in bars], dtype=np.float64)
    atrs = np.array([f["atr"] for f in features], dtype=np.float64)
    warmup = np.array([f["warmup_complete"] >= 1.0 for f in features], dtype=bool)
    return x, opens, highs, lows, closes, atrs, warmup


def _concat_valid(
    slices: list[tuple[np.ndarray, np.ndarray, np.ndarray]],
) -> tuple[np.ndarray, np.ndarray]:
    xs: list[np.ndarray] = []
    ys: list[np.ndarray] = []
    for x, y, mask in slices:
        valid = mask & (y >= 0)
        if np.any(valid):
            xs.append(x[valid])
            ys.append(y[valid])
    return np.concatenate(xs, axis=0), np.concatenate(ys, axis=0)


def _fmt_pf(val: float | None) -> str:
    return "n/a" if val is None else f"{val:.3f}"


def _fmt_pct(val: float | None) -> str:
    return "n/a" if val is None else f"{val * 100:.1f}%"


def _build_ai_signal_fn(
    *,
    trend_proba: np.ndarray,
    rev_proba: np.ndarray,
    regime_proba: np.ndarray,
    trend_thr: float,
    rev_thr: float,
    strategy_override: str,
    trend_cfg_mult: float,
    rev_cfg_mult: float,
    max_hold_bars: int,
    rev_chase_bars: int,
    extreme_vol_blocks_entry: bool,
):
    def _signal(idx: int, bar: BarInput, feat: dict[str, float]) -> EntrySignal | None:
        if feat["warmup_complete"] < 1.0 or feat["atr"] <= 0.0:
            return None

        # D-024: Extreme Volatility ALWAYS blocks new entries regardless of strategy_override.
        reg_cls = int(np.argmax(regime_proba[idx]))
        if extreme_vol_blocks_entry and reg_cls == 0:
            return None

        atr = feat["atr"]
        use_trend = strategy_override == "trend" or (strategy_override == "auto" and reg_cls == 1)
        use_rev = strategy_override == "reversal" or (strategy_override == "auto" and reg_cls == 2)

        if use_trend:
            p_long = float(trend_proba[idx, 1])
            p_short = float(trend_proba[idx, 2])
            if p_long >= trend_thr and p_long > p_short:
                return EntrySignal(
                    side="long",
                    strategy="trend",
                    order_kind="taker",
                    stop_distance_price=max(1.2 * atr, bar.close * 0.0018),
                    take_profit_price=bar.close + max(trend_cfg_mult * atr, bar.close * 0.0030),
                    trailing_atr_mult=trend_cfg_mult,
                    max_hold_bars=max_hold_bars,
                )
            if p_short >= trend_thr and p_short > p_long:
                return EntrySignal(
                    side="short",
                    strategy="trend",
                    order_kind="taker",
                    stop_distance_price=max(1.2 * atr, bar.close * 0.0018),
                    take_profit_price=bar.close - max(trend_cfg_mult * atr, bar.close * 0.0030),
                    trailing_atr_mult=trend_cfg_mult,
                    max_hold_bars=max_hold_bars,
                )

        if use_rev:
            p_long = float(rev_proba[idx, 1])
            p_short = float(rev_proba[idx, 2])
            if p_long >= rev_thr and p_long > p_short:
                return EntrySignal(
                    side="long",
                    strategy="reversal",
                    order_kind="maker",
                    stop_distance_price=max(rev_cfg_mult * atr, bar.close * 0.0012),
                    take_profit_price=bar.close + max(1.5 * atr, bar.close * 0.0020),
                    limit_price=bar.close,
                    max_hold_bars=max_hold_bars,
                    max_chase_bars=rev_chase_bars,
                )
            if p_short >= rev_thr and p_short > p_long:
                return EntrySignal(
                    side="short",
                    strategy="reversal",
                    order_kind="maker",
                    stop_distance_price=max(rev_cfg_mult * atr, bar.close * 0.0012),
                    take_profit_price=bar.close - max(1.5 * atr, bar.close * 0.0020),
                    limit_price=bar.close,
                    max_hold_bars=max_hold_bars,
                    max_chase_bars=rev_chase_bars,
                )
        return None

    return _signal


def main() -> None:
    parser = argparse.ArgumentParser(description="Train P4 LightGBM models and export ONNX")
    parser.add_argument("--config-dir", default="../config")
    parser.add_argument("--historical-dir", default="../data/historical")
    parser.add_argument("--models-dir", default="../models/active")
    parser.add_argument("--reports-dir", default="../data/reports")
    parser.add_argument("--initial-equity", type=float, default=10_000.0)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    cfg = load_app_config(args.config_dir)
    hist_dir = Path(args.historical_dir)
    models_dir = Path(args.models_dir)
    reports_dir = Path(args.reports_dir)
    reports_dir.mkdir(parents=True, exist_ok=True)

    fees = cfg.strategies.fees
    bnb_mult = 0.9 if fees.bnb_discount_enabled else 1.0
    taker_bps = fees.taker_bps * bnb_mult
    maker_bps = fees.maker_bps * bnb_mult

    trend_barrier = BarrierConfig(
        entry_fee_bps=taker_bps,
        exit_fee_bps=taker_bps,
        est_slippage_bps=2.0,
        tp_atr_mult=2.0,
        sl_atr_mult=1.2,
        tp_cost_mult=2.0,
        sl_cost_mult=1.5,
        max_hold_bars=120,
    )
    rev_barrier = BarrierConfig(
        entry_fee_bps=maker_bps,
        exit_fee_bps=taker_bps,
        est_slippage_bps=1.0,
        tp_atr_mult=1.5,
        sl_atr_mult=1.0,
        tp_cost_mult=2.0,
        sl_cost_mult=1.5,
        max_hold_bars=120,
    )

    active_assets = [a for a in cfg.assets.assets if a.enabled]
    sym_data: dict[str, dict[str, Any]] = {}
    for asset in active_assets:
        sym = asset.symbol
        logger.info("loading & building features for %s", sym)
        klines, funding_events = _load_symbol_data(hist_dir, sym, cfg.strategies.data.bar_timeframe)
        feat_engine = IncrementalFeatureEngine.from_strategies_config(cfg.strategies)
        bars, features = _build_bars_and_features(klines, funding_events, feat_engine)
        x, opens, highs, lows, closes, atrs, warmup = _extract_arrays(bars, features)
        y_trend, _, _ = compute_triple_barrier_labels(
            opens, highs, lows, closes, atrs, trend_barrier
        )
        y_rev, _, _ = compute_triple_barrier_labels(opens, highs, lows, closes, atrs, rev_barrier)
        r_vol, r_eff = compute_regime_metrics(closes, horizon_bars=30)
        sym_data[sym] = {
            "asset": asset,
            "bars": bars,
            "features": features,
            "funding_events": funding_events,
            "x": x,
            "y_trend": y_trend,
            "y_rev": y_rev,
            "r_vol": r_vol,
            "r_eff": r_eff,
            "warmup": warmup,
        }

    # Walk-forward windows derived from primary asset timeline (equal 1m calendar grid).
    primary_sym = active_assets[0].symbol
    primary_bars: list[BarInput] = sym_data[primary_sym]["bars"]
    windows = build_walk_forward_windows(
        [b.exchange_ts_ms for b in primary_bars],
        [b.close for b in primary_bars],
        purge_bars=trend_barrier.max_hold_bars,
        embargo_bars=60,
    )

    report: dict[str, Any] = {
        "generated_at_utc": datetime.now(tz=UTC).isoformat(),
        "bar_timeframe": cfg.strategies.data.bar_timeframe,
        "research_pool_utc": "2026-09-01 .. 2026-11-12",
        "holdout_excluded_from_utc": "2026-11-13T00:00:00+00:00",
        "barriers": {
            "trend_round_trip_cost_bps": trend_barrier.round_trip_cost_bps,
            "trend_tp_cost_mult": trend_barrier.tp_cost_mult,
            "trend_sl_cost_mult": trend_barrier.sl_cost_mult,
            "trend_expected_win_bps": (
                trend_barrier.round_trip_cost_bps * trend_barrier.tp_cost_mult
            ),
            "trend_expected_loss_bps": (
                trend_barrier.round_trip_cost_bps * trend_barrier.sl_cost_mult
            ),
            "reversal_round_trip_cost_bps": rev_barrier.round_trip_cost_bps,
            "reversal_tp_cost_mult": rev_barrier.tp_cost_mult,
            "reversal_sl_cost_mult": rev_barrier.sl_cost_mult,
            "reversal_expected_win_bps": rev_barrier.round_trip_cost_bps * rev_barrier.tp_cost_mult,
            "reversal_expected_loss_bps": (
                rev_barrier.round_trip_cost_bps * rev_barrier.sl_cost_mult
            ),
            "max_hold_bars": trend_barrier.max_hold_bars,
        },
        "models_exported": {},
        "oos_results": {a.symbol: {"normal_1x": [], "stress_2x": []} for a in active_assets},
        "oos_aggregate": {},
    }

    oos_trades_pool: dict[tuple[str, str], list[Any]] = {
        (a.symbol, sc): [] for a in active_assets for sc in ("normal_1x", "stress_2x")
    }
    oos_missed_pool: dict[tuple[str, str], int] = {
        (a.symbol, sc): 0 for a in active_assets for sc in ("normal_1x", "stress_2x")
    }

    for win in windows:
        logger.info("walk-forward window %d (%s)", win.window_id, win.regime)
        is_len = win.is_end - win.is_start
        sp = split_train_val_purged(
            is_len,
            train_fraction=0.75,
            purge_bars=trend_barrier.max_hold_bars,
            embargo_bars=60,
        )
        tr_s, tr_e = win.is_start, win.is_start + sp.train_end
        va_s, va_e = win.is_start + sp.val_start, win.is_start + sp.val_end

        # Regime thresholds fit ONLY on train slice.
        train_vols = np.concatenate([sym_data[a.symbol]["r_vol"][tr_s:tr_e] for a in active_assets])
        train_effs = np.concatenate([sym_data[a.symbol]["r_eff"][tr_s:tr_e] for a in active_assets])
        vol_thr, eff_thr = fit_regime_thresholds(train_vols, train_effs)

        x_tr_t, y_tr_t = _concat_valid(
            [
                (
                    sym_data[a.symbol]["x"][tr_s:tr_e],
                    sym_data[a.symbol]["y_trend"][tr_s:tr_e],
                    sym_data[a.symbol]["warmup"][tr_s:tr_e],
                )
                for a in active_assets
            ]
        )
        x_va_t, y_va_t = _concat_valid(
            [
                (
                    sym_data[a.symbol]["x"][va_s:va_e],
                    sym_data[a.symbol]["y_trend"][va_s:va_e],
                    sym_data[a.symbol]["warmup"][va_s:va_e],
                )
                for a in active_assets
            ]
        )
        trend_bundle = train_and_calibrate_bundle(
            x_tr_t,
            y_tr_t,
            x_va_t,
            y_va_t,
            expected_win_bps=trend_barrier.round_trip_cost_bps * trend_barrier.tp_cost_mult,
            expected_loss_bps=trend_barrier.round_trip_cost_bps * trend_barrier.sl_cost_mult,
            cost_bps=trend_barrier.round_trip_cost_bps,
            default_threshold=cfg.strategies.trend.prob_threshold,
            seed=args.seed + win.window_id,
            n_estimators=180,
        )

        x_tr_r, y_tr_r = _concat_valid(
            [
                (
                    sym_data[a.symbol]["x"][tr_s:tr_e],
                    sym_data[a.symbol]["y_rev"][tr_s:tr_e],
                    sym_data[a.symbol]["warmup"][tr_s:tr_e],
                )
                for a in active_assets
            ]
        )
        x_va_r, y_va_r = _concat_valid(
            [
                (
                    sym_data[a.symbol]["x"][va_s:va_e],
                    sym_data[a.symbol]["y_rev"][va_s:va_e],
                    sym_data[a.symbol]["warmup"][va_s:va_e],
                )
                for a in active_assets
            ]
        )
        rev_bundle = train_and_calibrate_bundle(
            x_tr_r,
            y_tr_r,
            x_va_r,
            y_va_r,
            expected_win_bps=rev_barrier.round_trip_cost_bps * rev_barrier.tp_cost_mult,
            expected_loss_bps=rev_barrier.round_trip_cost_bps * rev_barrier.sl_cost_mult,
            cost_bps=rev_barrier.round_trip_cost_bps,
            default_threshold=cfg.strategies.reversal.prob_threshold,
            seed=args.seed + 100 + win.window_id,
            n_estimators=180,
        )

        x_tr_g, y_tr_g = _concat_valid(
            [
                (
                    sym_data[a.symbol]["x"][tr_s:tr_e],
                    label_regimes_from_thresholds(
                        sym_data[a.symbol]["r_vol"][tr_s:tr_e],
                        sym_data[a.symbol]["r_eff"][tr_s:tr_e],
                        extreme_vol_threshold=vol_thr,
                        trend_eff_threshold=eff_thr,
                    ),
                    sym_data[a.symbol]["warmup"][tr_s:tr_e],
                )
                for a in active_assets
            ]
        )
        x_va_g, y_va_g = _concat_valid(
            [
                (
                    sym_data[a.symbol]["x"][va_s:va_e],
                    label_regimes_from_thresholds(
                        sym_data[a.symbol]["r_vol"][va_s:va_e],
                        sym_data[a.symbol]["r_eff"][va_s:va_e],
                        extreme_vol_threshold=vol_thr,
                        trend_eff_threshold=eff_thr,
                    ),
                    sym_data[a.symbol]["warmup"][va_s:va_e],
                )
                for a in active_assets
            ]
        )
        reg_bundle = train_and_calibrate_bundle(
            x_tr_g,
            y_tr_g,
            x_va_g,
            y_va_g,
            seed=args.seed + 200 + win.window_id,
            n_estimators=150,
        )

        t_thr = trend_bundle.threshold.selected_threshold if trend_bundle.threshold else 0.70
        r_thr = rev_bundle.threshold.selected_threshold if rev_bundle.threshold else 0.70

        for asset in active_assets:
            sym = asset.symbol
            sd = sym_data[sym]
            x_oos = sd["x"][win.oos_start : win.oos_end]
            p_trend = apply_temperature_scaling(
                np.asarray(trend_bundle.model.predict_proba(x_oos), dtype=np.float64),
                trend_bundle.calibration.temperature,
            )
            p_rev = apply_temperature_scaling(
                np.asarray(rev_bundle.model.predict_proba(x_oos), dtype=np.float64),
                rev_bundle.calibration.temperature,
            )
            p_reg = apply_temperature_scaling(
                np.asarray(reg_bundle.model.predict_proba(x_oos), dtype=np.float64),
                reg_bundle.calibration.temperature,
            )

            w_bars = sd["bars"][win.oos_start : win.oos_end]
            w_feats = sd["features"][win.oos_start : win.oos_end]
            w_funding: list[FundingEvent] = [
                fe
                for fe in sd["funding_events"]
                if w_bars[0].exchange_ts_ms <= fe.ts_ms <= w_bars[-1].close_ts_ms
            ]
            sig_fn = _build_ai_signal_fn(
                trend_proba=p_trend,
                rev_proba=p_rev,
                regime_proba=p_reg,
                trend_thr=t_thr,
                rev_thr=r_thr,
                strategy_override=asset.strategy_override,
                trend_cfg_mult=cfg.strategies.trend.trailing_atr_mult,
                rev_cfg_mult=cfg.strategies.reversal.stop_atr_mult,
                max_hold_bars=trend_barrier.max_hold_bars,
                rev_chase_bars=cfg.strategies.reversal.post_only_max_chase,
                extreme_vol_blocks_entry=cfg.strategies.regime.extreme_volatility_blocks_entry,
            )

            for sc_name, mult in (("normal_1x", 1), ("stress_2x", 2)):
                params = BacktestParams.from_configs(
                    cfg.strategies,
                    cfg.risk,
                    max_notional_usd=asset.max_notional_usd,
                    initial_equity_usd=args.initial_equity,
                    slippage_multiplier=float(mult),
                    latency_multiplier=mult,
                )
                res = run_event_driven_backtest(
                    symbol=sym,
                    bars=w_bars,
                    features=w_feats,
                    funding_events=w_funding,
                    signal_fn=sig_fn,
                    params=params,
                )
                wm = compute_metrics(
                    symbol=sym,
                    trades=res.trades,
                    equity_curve=res.equity_curve,
                    initial_equity_usd=args.initial_equity,
                    missed_fills=res.missed_fills,
                )
                oos_trades_pool[(sym, sc_name)].extend(res.trades)
                oos_missed_pool[(sym, sc_name)] += res.missed_fills
                report["oos_results"][sym][sc_name].append(
                    {
                        "window_id": win.window_id,
                        "regime": win.regime,
                        "start_utc": datetime.fromtimestamp(
                            win.start_ts_ms / 1000, tz=UTC
                        ).strftime("%Y-%m-%d"),
                        "end_utc": datetime.fromtimestamp(win.end_ts_ms / 1000, tz=UTC).strftime(
                            "%Y-%m-%d"
                        ),
                        "trend_threshold": t_thr,
                        "reversal_threshold": r_thr,
                        "metrics": wm.to_dict(),
                    }
                )

    # Aggregate OOS across windows per symbol & scenario.
    total_oos_days = (
        sum((w.end_ts_ms - w.start_ts_ms) for w in windows) / 86_400_000.0 if windows else 1.0
    )
    for asset in active_assets:
        sym = asset.symbol
        report["oos_aggregate"][sym] = {}
        for sc_name in ("normal_1x", "stress_2x"):
            trades = oos_trades_pool[(sym, sc_name)]
            eq = [args.initial_equity]
            for tr in trades:
                eq.append(eq[-1] + tr.net_pnl_usd)
            tpy = (len(trades) / max(total_oos_days, 1e-6)) * 365.0
            agg = compute_metrics(
                symbol=sym,
                trades=trades,
                equity_curve=eq,
                initial_equity_usd=args.initial_equity,
                missed_fills=oos_missed_pool[(sym, sc_name)],
                bars_per_year=max(tpy, 1.0),
            )
            report["oos_aggregate"][sym][sc_name] = agg.to_dict()

    # Train final exportable models on full research pool (75% train / purge+embargo / 25% val).
    logger.info("training final models on research pool for ONNX export -> %s", models_dir)
    n_total = len(primary_bars)
    sp_f = split_train_val_purged(
        n_total,
        train_fraction=0.75,
        purge_bars=trend_barrier.max_hold_bars,
        embargo_bars=60,
    )
    vol_all = np.concatenate([sym_data[a.symbol]["r_vol"][: sp_f.train_end] for a in active_assets])
    eff_all = np.concatenate([sym_data[a.symbol]["r_eff"][: sp_f.train_end] for a in active_assets])
    vol_thr_f, eff_thr_f = fit_regime_thresholds(vol_all, eff_all)

    export_specs = [
        ("trend", "y_trend", DIRECTION_CLASSES, trend_barrier, cfg.strategies.trend.prob_threshold),
        (
            "reversal",
            "y_rev",
            DIRECTION_CLASSES,
            rev_barrier,
            cfg.strategies.reversal.prob_threshold,
        ),
        ("regime", "regime", REGIME_CLASSES, None, 0.50),
    ]
    for model_name, key, class_labels, bcfg, default_thr in export_specs:
        if key == "regime":
            x_tr, y_tr = _concat_valid(
                [
                    (
                        sym_data[a.symbol]["x"][: sp_f.train_end],
                        label_regimes_from_thresholds(
                            sym_data[a.symbol]["r_vol"][: sp_f.train_end],
                            sym_data[a.symbol]["r_eff"][: sp_f.train_end],
                            extreme_vol_threshold=vol_thr_f,
                            trend_eff_threshold=eff_thr_f,
                        ),
                        sym_data[a.symbol]["warmup"][: sp_f.train_end],
                    )
                    for a in active_assets
                ]
            )
            x_va, y_va = _concat_valid(
                [
                    (
                        sym_data[a.symbol]["x"][sp_f.val_start : sp_f.val_end],
                        label_regimes_from_thresholds(
                            sym_data[a.symbol]["r_vol"][sp_f.val_start : sp_f.val_end],
                            sym_data[a.symbol]["r_eff"][sp_f.val_start : sp_f.val_end],
                            extreme_vol_threshold=vol_thr_f,
                            trend_eff_threshold=eff_thr_f,
                        ),
                        sym_data[a.symbol]["warmup"][sp_f.val_start : sp_f.val_end],
                    )
                    for a in active_assets
                ]
            )
            bundle = train_and_calibrate_bundle(x_tr, y_tr, x_va, y_va, seed=args.seed + 900)
        else:
            x_tr, y_tr = _concat_valid(
                [
                    (
                        sym_data[a.symbol]["x"][: sp_f.train_end],
                        sym_data[a.symbol][key][: sp_f.train_end],
                        sym_data[a.symbol]["warmup"][: sp_f.train_end],
                    )
                    for a in active_assets
                ]
            )
            x_va, y_va = _concat_valid(
                [
                    (
                        sym_data[a.symbol]["x"][sp_f.val_start : sp_f.val_end],
                        sym_data[a.symbol][key][sp_f.val_start : sp_f.val_end],
                        sym_data[a.symbol]["warmup"][sp_f.val_start : sp_f.val_end],
                    )
                    for a in active_assets
                ]
            )
            assert bcfg is not None
            bundle = train_and_calibrate_bundle(
                x_tr,
                y_tr,
                x_va,
                y_va,
                expected_win_bps=bcfg.round_trip_cost_bps * bcfg.tp_cost_mult,
                expected_loss_bps=bcfg.round_trip_cost_bps * bcfg.sl_cost_mult,
                cost_bps=bcfg.round_trip_cost_bps,
                default_threshold=default_thr,
                seed=args.seed + (500 if model_name == "trend" else 700),
            )

        sel_thr = bundle.threshold.selected_threshold if bundle.threshold else default_thr
        val_summary: dict[str, Any] = {
            "log_loss_before": bundle.calibration.log_loss_before,
            "log_loss_after": bundle.calibration.log_loss_after,
            "brier_before": bundle.calibration.brier_before,
            "brier_after": bundle.calibration.brier_after,
            "train_samples": int(len(y_tr)),
            "val_samples": int(len(y_va)),
        }
        if bundle.threshold is not None:
            val_summary["val_trades_at_thr"] = bundle.threshold.val_trades
            val_summary["val_precision_at_thr"] = bundle.threshold.val_precision
            val_summary["val_proxy_expectancy_bps"] = bundle.threshold.val_proxy_expectancy_bps
            val_summary["threshold_is_fallback"] = bundle.threshold.is_fallback
            val_summary["threshold_default"] = bundle.threshold.default_threshold
            val_summary["threshold_grid_summary"] = bundle.threshold.grid_summary

        onnx_path, meta_path, max_diff = export_lightgbm_to_onnx(
            model=bundle.model,
            model_name=model_name,
            output_dir=models_dir,
            x_verify=x_va[: min(2000, len(x_va))],
            feature_names=MODEL_FEATURE_NAMES,
            class_labels=class_labels,
            temperature=bundle.calibration.temperature,
            selected_threshold=sel_thr,
            training_data_range_utc="2026-09-01..2026-11-12",
            holdout_excluded_from_utc="2026-11-13T00:00:00+00:00",
            val_metrics=val_summary,
        )
        logger.info(
            "exported %s (max_abs_diff=%.3e, temp=%.4f, thr=%.2f, fallback=%s)",
            onnx_path,
            max_diff,
            bundle.calibration.temperature,
            sel_thr,
            bundle.threshold.is_fallback if bundle.threshold else False,
        )
        report["models_exported"][model_name] = {
            "onnx_path": str(onnx_path),
            "meta_path": str(meta_path),
            "max_abs_diff_vs_lgbm": max_diff,
            "temperature": bundle.calibration.temperature,
            "selected_threshold": sel_thr,
            "val_metrics": val_summary,
        }

    # Write JSON and Markdown summary report.
    json_path = reports_dir / "p4_training_report.json"
    md_path = reports_dir / "p4_training_report.md"
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    md = [
        "# P4 LightGBM Training & ONNX Export Report (Holdout Final TERKUNCI)",
        "",
        f"- Generated UTC: `{report['generated_at_utc']}`",
        "- Research Pool: `2026-09-01 .. 2026-11-12 UTC`",
        "- Holdout Locked (P5): `>= 2026-11-13 UTC` (tidak disentuh)",
        "- Proxy Mode: `is_l2_proxy=1.0`, `is_oi_proxy=1.0`",
        (
            f"- Triple-Barrier Cost: Trend `{trend_barrier.round_trip_cost_bps:.1f}` bps "
            f"(TP `{trend_barrier.tp_cost_mult:.1f}x` / SL `{trend_barrier.sl_cost_mult:.1f}x`) "
            f"/ Reversal `{rev_barrier.round_trip_cost_bps:.1f}` bps "
            f"(TP `{rev_barrier.tp_cost_mult:.1f}x` / SL `{rev_barrier.sl_cost_mult:.1f}x`) "
            f"/ Max Hold `{trend_barrier.max_hold_bars}` bars"
        ),
        "",
        "## Exported Models (`models/active/`)",
        "",
        (
            "| Model | Temp | Thr P* | Fallback | Val Trades | "
            "LogLoss Before→After | Brier Before→After | ONNX max diff |"
        ),
        "| :--- | ---: | ---: | :--- | ---: | :--- | :--- | ---: |",
    ]
    for name, info in report["models_exported"].items():
        vm = info["val_metrics"]
        fb = "YES" if vm.get("threshold_is_fallback") else "no"
        vt = vm.get("val_trades_at_thr", "n/a")
        md.append(
            f"| `{name}` | {info['temperature']:.3f} | {info['selected_threshold']:.2f} "
            f"| `{fb}` | {vt} "
            f"| {vm['log_loss_before']:.4f} → {vm['log_loss_after']:.4f} "
            f"| {vm['brier_before']:.4f} → {vm['brier_after']:.4f} "
            f"| `{info['max_abs_diff_vs_lgbm']:.2e}` |"
        )
    md.append("")
    for name, info in report["models_exported"].items():
        grid_rows = info["val_metrics"].get("threshold_grid_summary")
        if not grid_rows:
            continue
        md.extend(
            [
                f"### Validation Threshold Grid — `{name}`",
                "",
                "| Threshold | Val Trades | Precision | Proxy Exp (bps) |",
                "| ---: | ---: | ---: | ---: |",
            ]
        )
        for gr in grid_rows:
            md.append(
                f"| {gr['threshold']:.2f} | {gr['trades']} "
                f"| {gr['precision'] * 100:.1f}% | {gr['proxy_expectancy_bps']:.2f} |"
            )
        md.append("")

    for asset in active_assets:
        sym = asset.symbol
        for sc_name in ("normal_1x", "stress_2x"):
            am = report["oos_aggregate"][sym][sc_name]
            md.extend(
                [
                    f"## OOS {sym} — `{asset.strategy_override}` — `{sc_name}`",
                    "",
                    (
                        f"- Trades: `{am['trade_count']}` (missed: `{am['missed_fills']}`, "
                        f"fill ratio: `{am['fill_ratio'] * 100:.1f}%`)"
                    ),
                    (
                        f"- Win Rate: `{am['win_rate'] * 100:.2f}%` | "
                        f"PF: `{_fmt_pf(am['profit_factor'])}` | "
                        f"MDD: `{am['max_drawdown_pct']:.2f}%`"
                    ),
                    (
                        f"- Gross: `${am['gross_pnl_usd']:.2f}` | "
                        f"Fees: `${am['total_fees_usd']:.2f}` | "
                        f"Funding: `${am['total_funding_usd']:.2f}` | "
                        f"**Net: `${am['net_pnl_usd']:.2f}`**"
                    ),
                    (
                        f"- Expectancy: `${am['expectancy_usd']:.4f}` "
                        f"(`{am['expectancy_bps']:.2f}` bps) | "
                        f"Fee/GrossProfit: `{_fmt_pct(am['fee_share_of_gross_profit'])}`"
                    ),
                    "",
                    (
                        "| Win | Rezim | OOS | Thr T/R | Trades | Win% | PF | "
                        "Gross $ | Fee $ | Net $ |"
                    ),
                    "| ---: | :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
                ]
            )
            for wr in report["oos_results"][sym][sc_name]:
                m = wr["metrics"]
                md.append(
                    f"| {wr['window_id']} | `{wr['regime']}` | {wr['start_utc']}..{wr['end_utc']} "
                    f"| {wr['trend_threshold']:.2f}/{wr['reversal_threshold']:.2f} "
                    f"| {m['trade_count']} | {m['win_rate'] * 100:.1f}% "
                    f"| {_fmt_pf(m['profit_factor'])} "
                    f"| {m['gross_pnl_usd']:.2f} | {m['total_fees_usd']:.2f} "
                    f"| {m['net_pnl_usd']:.2f} |"
                )
            md.append("")

    md_path.write_text("\n".join(md) + "\n", encoding="utf-8")
    logger.info("saved P4 reports: %s and %s", json_path, md_path)


if __name__ == "__main__":
    main()
