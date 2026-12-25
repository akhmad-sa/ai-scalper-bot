"""ONE-SHOT final holdout evaluation runner for P5 GO / NO-GO gate.

Uses the ALREADY EXPORTED ONNX artifacts in `models/active/` without retraining,
re-calibrating, or tuning any threshold. Strictly requires
`--confirm-one-shot-holdout` to prevent accidental repeated peeking.
"""

from __future__ import annotations

import argparse
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import polars as pl

from scalper_research import load_app_config
from scalper_research.backtest.engine import (
    BacktestParams,
    FundingEvent,
    run_event_driven_backtest,
)
from scalper_research.backtest.features import BarInput, IncrementalFeatureEngine
from scalper_research.backtest.metrics import compute_metrics
from scalper_research.backtest.regimes import (
    HOLDOUT_START_MS,
    classify_regime,
    compute_window_stats,
)
from scalper_research.export.onnx_export import run_onnx_proba, sha256_file
from scalper_research.training.calibration import apply_temperature_scaling
from scalper_research.training.run_training import _build_ai_signal_fn, _extract_arrays

logger = logging.getLogger(__name__)


def _load_full_symbol_split(
    historical_dir: Path, symbol: str, timeframe: str
) -> tuple[pl.DataFrame, pl.DataFrame, list[FundingEvent], list[FundingEvent]]:
    kline_files = sorted(
        (historical_dir / "klines" / f"symbol={symbol}" / f"interval={timeframe}").glob("*.parquet")
    )
    if not kline_files:
        raise FileNotFoundError(f"no kline parquet files found for {symbol} ({timeframe})")
    all_k = pl.concat([pl.read_parquet(p) for p in kline_files]).sort("exchange_ts_ms")
    warmup_k = all_k.filter(pl.col("exchange_ts_ms") < HOLDOUT_START_MS)
    holdout_k = all_k.filter(pl.col("exchange_ts_ms") >= HOLDOUT_START_MS)

    f_files = sorted((historical_dir / "fundingRate" / f"symbol={symbol}").glob("*.parquet"))
    warmup_f: list[FundingEvent] = []
    holdout_f: list[FundingEvent] = []
    if f_files:
        all_f = pl.concat([pl.read_parquet(p) for p in f_files]).sort("exchange_ts_ms")
        for row in all_f.iter_rows(named=True):
            ev = FundingEvent(
                ts_ms=int(row["exchange_ts_ms"]),
                rate=float(row["funding_rate"]),
                interval_hours=int(row["funding_interval_hours"]),
            )
            if ev.ts_ms < HOLDOUT_START_MS:
                warmup_f.append(ev)
            else:
                holdout_f.append(ev)
    return warmup_k, holdout_k, warmup_f, holdout_f


def _build_holdout_bars_with_warmup(
    warmup_k: pl.DataFrame,
    holdout_k: pl.DataFrame,
    warmup_f: list[FundingEvent],
    holdout_f: list[FundingEvent],
    engine: IncrementalFeatureEngine,
) -> tuple[list[BarInput], list[dict[str, float]]]:
    """Warm up causal indicator state on research pool, return holdout bars/features only."""
    # Feed only the last 2000 research bars (~33h) to warm up all EMAs/ADX/ATR/RSI/VWAP/funding.
    tail_warmup = warmup_k.tail(2000)
    tail_start_ms = int(tail_warmup["exchange_ts_ms"][0]) if not tail_warmup.is_empty() else 0
    w_events = [fe for fe in warmup_f if fe.ts_ms >= tail_start_ms]
    # Include the last funding event before tail_start_ms so funding_rate is seeded causally.
    pre_events = [fe for fe in warmup_f if fe.ts_ms < tail_start_ms]
    f_idx = 0
    seeded = pre_events[-1].rate if pre_events else None

    for row_i, row in enumerate(tail_warmup.iter_rows(named=True)):
        close_ts = int(row["close_time"])
        ev_rate = seeded if row_i == 0 else None
        while f_idx < len(w_events) and w_events[f_idx].ts_ms <= close_ts:
            ev_rate = w_events[f_idx].rate
            f_idx += 1
        engine.update(
            BarInput(
                exchange_ts_ms=int(row["exchange_ts_ms"]),
                close_ts_ms=close_ts,
                open=float(row["open"]),
                high=float(row["high"]),
                low=float(row["low"]),
                close=float(row["close"]),
                volume=float(row["volume"]),
                taker_buy_volume=float(row["taker_buy_volume"]),
                funding_rate_event=ev_rate,
            )
        )

    # Now iterate strictly over holdout bars.
    bars: list[BarInput] = []
    features: list[dict[str, float]] = []
    hf_idx = 0
    for row in holdout_k.iter_rows(named=True):
        close_ts = int(row["close_time"])
        ev_rate = None
        while hf_idx < len(holdout_f) and holdout_f[hf_idx].ts_ms <= close_ts:
            ev_rate = holdout_f[hf_idx].rate
            hf_idx += 1
        b = BarInput(
            exchange_ts_ms=int(row["exchange_ts_ms"]),
            close_ts_ms=close_ts,
            open=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=float(row["volume"]),
            taker_buy_volume=float(row["taker_buy_volume"]),
            funding_rate_event=ev_rate,
        )
        bars.append(b)
        features.append(engine.update(b))
    return bars, features


def _load_model_bundle(models_dir: Path, name: str) -> tuple[Path, dict[str, Any]]:
    onnx_path = models_dir / f"{name}.onnx"
    meta_path = models_dir / f"{name}.meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    actual_sha = sha256_file(onnx_path)
    if actual_sha != meta["onnx_sha256"]:
        raise ValueError(f"SHA-256 mismatch for {onnx_path}")
    return onnx_path, meta


def _check_go_criteria(normal: dict[str, Any], stress: dict[str, Any]) -> dict[str, Any]:
    checks = {
        "expectancy_positive": normal["expectancy_usd"] > 0.0,
        "profit_factor_gte_1_2": (
            normal["profit_factor"] is not None and normal["profit_factor"] >= 1.2
        ),
        "max_drawdown_lte_10_pct": normal["max_drawdown_pct"] <= 10.0,
        "trade_count_gte_300": normal["trade_count"] >= 300,
        "stress_2x_positive": stress["net_pnl_usd"] > 0.0 and stress["expectancy_usd"] > 0.0,
    }
    return {
        "checks": checks,
        "decision": "GO" if all(checks.values()) else "NO-GO",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="ONE-SHOT P5 final holdout evaluation")
    parser.add_argument("--config-dir", default="../config")
    parser.add_argument("--historical-dir", default="../data/historical")
    parser.add_argument("--models-dir", default="../models/active")
    parser.add_argument("--output-json", default="../data/reports/p5_holdout_report.json")
    parser.add_argument("--initial-equity", type=float, default=10_000.0)
    parser.add_argument("--window-days", type=int, default=6)
    parser.add_argument("--confirm-one-shot-holdout", action="store_true")
    args = parser.parse_args()

    if not args.confirm_one_shot_holdout:
        raise SystemExit(
            "Refusing to access final holdout without --confirm-one-shot-holdout flag."
        )

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    cfg = load_app_config(args.config_dir)
    hist_dir = Path(args.historical_dir)
    models_dir = Path(args.models_dir)
    out_json = Path(args.output_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)

    trend_onnx, trend_meta = _load_model_bundle(models_dir, "trend")
    rev_onnx, rev_meta = _load_model_bundle(models_dir, "reversal")
    reg_onnx, reg_meta = _load_model_bundle(models_dir, "regime")

    t_temp = float(trend_meta["calibration"]["temperature"])
    r_temp = float(rev_meta["calibration"]["temperature"])
    g_temp = float(reg_meta["calibration"]["temperature"])
    t_thr = float(trend_meta["selected_threshold"])
    r_thr = float(rev_meta["selected_threshold"])

    report: dict[str, Any] = {
        "evaluated_at_utc": datetime.now(tz=UTC).isoformat(),
        "holdout_period_utc": "2026-11-13 00:00 .. 2026-11-30 23:59",
        "models_used": {
            "trend": {
                "sha256": trend_meta["onnx_sha256"],
                "temperature": t_temp,
                "threshold": t_thr,
            },
            "reversal": {
                "sha256": rev_meta["onnx_sha256"],
                "temperature": r_temp,
                "threshold": r_thr,
            },
            "regime": {
                "sha256": reg_meta["onnx_sha256"],
                "temperature": g_temp,
            },
        },
        "criteria": {
            "expectancy_usd": "> 0",
            "profit_factor": ">= 1.2",
            "max_drawdown_pct": "<= 10.0%",
            "trade_count_oos": ">= 300",
            "stress_2x_slippage_latency": "net_pnl > 0 & expectancy > 0",
        },
        "symbols": {},
    }

    combined_trades: dict[str, list[Any]] = {"normal_1x": [], "stress_2x": []}
    combined_missed: dict[str, int] = {"normal_1x": 0, "stress_2x": 0}

    for asset in cfg.assets.assets:
        if not asset.enabled:
            continue
        sym = asset.symbol
        logger.info(
            "running ONE-SHOT holdout eval for %s (override=%s)", sym, asset.strategy_override
        )
        warmup_k, holdout_k, warmup_f, holdout_f = _load_full_symbol_split(
            hist_dir, sym, cfg.strategies.data.bar_timeframe
        )
        feat_engine = IncrementalFeatureEngine.from_strategies_config(cfg.strategies)
        bars, features = _build_holdout_bars_with_warmup(
            warmup_k, holdout_k, warmup_f, holdout_f, feat_engine
        )
        x_hold, *_ = _extract_arrays(bars, features)

        p_trend = apply_temperature_scaling(run_onnx_proba(trend_onnx, x_hold), t_temp)
        p_rev = apply_temperature_scaling(run_onnx_proba(rev_onnx, x_hold), r_temp)
        p_reg = apply_temperature_scaling(run_onnx_proba(reg_onnx, x_hold), g_temp)

        # Split holdout into non-overlapping fixed windows for per-window reporting.
        win_len = args.window_days * 1440
        raw_slices: list[tuple[int, int]] = []
        pos = 0
        while pos < len(bars):
            end = min(pos + win_len, len(bars))
            if end - pos >= 1440:
                raw_slices.append((pos, end))
            pos = end

        all_closes = [b.close for b in bars]
        slice_stats = [compute_window_stats(all_closes[s:e]) for (s, e) in raw_slices]
        vols = sorted(s[1] for s in slice_stats)
        med_vol = vols[len(vols) // 2]
        hi_vol = (
            max(vols[-1], med_vol * 1.15)
            if len(vols) == 1
            else max(vols[min(len(vols) - 1, int(len(vols) * 0.75))], med_vol * 1.15)
        )

        sym_entry: dict[str, Any] = {
            "strategy_override": asset.strategy_override,
            "holdout_bars": len(bars),
            "scenarios": {},
        }
        for sc_name, mult in (("normal_1x", 1), ("stress_2x", 2)):
            params = BacktestParams.from_configs(
                cfg.strategies,
                cfg.risk,
                max_notional_usd=asset.max_notional_usd,
                initial_equity_usd=args.initial_equity,
                slippage_multiplier=float(mult),
                latency_multiplier=mult,
            )
            win_reports: list[dict[str, Any]] = []
            sym_trades: list[Any] = []
            sym_missed = 0
            for wi, ((s, e), (ret, vol, dd)) in enumerate(
                zip(raw_slices, slice_stats, strict=True), start=1
            ):
                label = classify_regime(ret, vol, dd, median_vol=med_vol, high_vol_threshold=hi_vol)
                w_bars = bars[s:e]
                w_feats = features[s:e]
                w_funding = [
                    fe
                    for fe in holdout_f
                    if w_bars[0].exchange_ts_ms <= fe.ts_ms <= w_bars[-1].close_ts_ms
                ]
                sig_fn = _build_ai_signal_fn(
                    trend_proba=p_trend[s:e],
                    rev_proba=p_rev[s:e],
                    regime_proba=p_reg[s:e],
                    trend_thr=t_thr,
                    rev_thr=r_thr,
                    strategy_override=asset.strategy_override,
                    trend_cfg_mult=cfg.strategies.trend.trailing_atr_mult,
                    rev_cfg_mult=cfg.strategies.reversal.stop_atr_mult,
                    max_hold_bars=30,
                    rev_chase_bars=cfg.strategies.reversal.post_only_max_chase,
                    extreme_vol_blocks_entry=cfg.strategies.regime.extreme_volatility_blocks_entry,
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
                sym_trades.extend(res.trades)
                sym_missed += res.missed_fills
                win_reports.append(
                    {
                        "window_id": wi,
                        "regime": label,
                        "start_utc": datetime.fromtimestamp(
                            w_bars[0].exchange_ts_ms / 1000, tz=UTC
                        ).strftime("%Y-%m-%d"),
                        "end_utc": datetime.fromtimestamp(
                            w_bars[-1].exchange_ts_ms / 1000, tz=UTC
                        ).strftime("%Y-%m-%d"),
                        "metrics": wm.to_dict(),
                    }
                )

            eq = [args.initial_equity]
            for tr in sym_trades:
                eq.append(eq[-1] + tr.net_pnl_usd)
            total_days = max(len(bars) / 1440.0, 1.0)
            tpy = (len(sym_trades) / total_days) * 365.0
            agg = compute_metrics(
                symbol=sym,
                trades=sym_trades,
                equity_curve=eq,
                initial_equity_usd=args.initial_equity,
                missed_fills=sym_missed,
                bars_per_year=max(tpy, 1.0),
            )
            sym_entry["scenarios"][sc_name] = {
                "aggregate": agg.to_dict(),
                "windows": win_reports,
            }
            combined_trades[sc_name].extend(sym_trades)
            combined_missed[sc_name] += sym_missed

        sym_entry["verdict"] = _check_go_criteria(
            sym_entry["scenarios"]["normal_1x"]["aggregate"],
            sym_entry["scenarios"]["stress_2x"]["aggregate"],
        )
        report["symbols"][sym] = sym_entry

    # Portfolio combined view (chronological by exit_ts_ms).
    combined_agg: dict[str, Any] = {}
    for sc_name in ("normal_1x", "stress_2x"):
        sorted_tr = sorted(combined_trades[sc_name], key=lambda t: t.exit_ts_ms)
        eq = [args.initial_equity]
        for tr in sorted_tr:
            eq.append(eq[-1] + tr.net_pnl_usd)
        tpy = (len(sorted_tr) / 18.0) * 365.0
        combined_agg[sc_name] = compute_metrics(
            symbol="PORTFOLIO",
            trades=sorted_tr,
            equity_curve=eq,
            initial_equity_usd=args.initial_equity,
            missed_fills=combined_missed[sc_name],
            bars_per_year=max(tpy, 1.0),
        ).to_dict()
    report["portfolio"] = {
        "scenarios": combined_agg,
        "verdict": _check_go_criteria(combined_agg["normal_1x"], combined_agg["stress_2x"]),
    }

    out_json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    logger.info(
        "ONE-SHOT holdout evaluation complete -> %s | portfolio_verdict=%s",
        out_json,
        report["portfolio"]["verdict"]["decision"],
    )


if __name__ == "__main__":
    main()
