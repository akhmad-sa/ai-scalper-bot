"""Export candles, EMA/VWAP, trade markers, and AI confidence for Interactive Trade Replay.

Writes the JSON payload consumed by `GET /api/replay` in `ui/app.py` (TradingView Lightweight
Charts format: integer Unix timestamps in seconds, strictly ascending and unique).
Cold-path tool only (AGENTS.md #6): never run inside the live execution container.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from scalper_research import load_app_config
from scalper_research.backtest.baseline import build_baseline_signal_fn
from scalper_research.backtest.engine import (
    BacktestParams,
    FundingEvent,
    run_event_driven_backtest,
)
from scalper_research.backtest.features import BarInput, IncrementalFeatureEngine
from scalper_research.backtest.run_baseline import _build_bars_and_features
from scalper_research.export.onnx_export import run_onnx_proba
from scalper_research.training.calibration import apply_temperature_scaling
from scalper_research.training.run_training import _build_ai_signal_fn, _extract_arrays


def _finite(val: float) -> bool:
    return not (math.isnan(val) or math.isinf(val))


def build_replay_payload(
    *,
    symbol: str,
    timeframe: str,
    bars: list[BarInput],
    features: list[dict[str, float]],
    trades: list[Any],
    confidence_values: list[float] | None = None,
    note: str = "",
) -> dict[str, Any]:
    """Convert causal bars/features/trades into Lightweight Charts replay JSON."""
    candles: list[dict[str, Any]] = []
    ema_fast: list[dict[str, Any]] = []
    vwap: list[dict[str, Any]] = []
    confidence: list[dict[str, Any]] = []
    seen_ts: set[int] = set()

    for idx, bar in enumerate(bars):
        ts_sec = int(bar.exchange_ts_ms // 1000)
        if ts_sec in seen_ts:
            continue
        seen_ts.add(ts_sec)

        candles.append(
            {
                "time": ts_sec,
                "open": round(bar.open, 4),
                "high": round(bar.high, 4),
                "low": round(bar.low, 4),
                "close": round(bar.close, 4),
            }
        )
        feat = features[idx]
        if _finite(feat["ema_fast"]) and feat["ema_fast"] > 0.0:
            ema_fast.append({"time": ts_sec, "value": round(feat["ema_fast"], 4)})
        if _finite(feat["vwap"]) and feat["vwap"] > 0.0:
            vwap.append({"time": ts_sec, "value": round(feat["vwap"], 4)})
        if confidence_values is not None and idx < len(confidence_values):
            cv = float(confidence_values[idx])
            if _finite(cv):
                confidence.append({"time": ts_sec, "value": round(cv, 4)})

    markers: list[dict[str, Any]] = []
    for tr in trades:
        entry_sec = int(tr.entry_ts_ms // 1000)
        exit_sec = int(tr.exit_ts_ms // 1000)
        is_long = str(tr.side).lower() == "long"
        markers.append(
            {
                "time": entry_sec,
                "position": "belowBar" if is_long else "aboveBar",
                "color": "#22c55e" if is_long else "#ef4444",
                "shape": "arrowUp" if is_long else "arrowDown",
                "text": f"{'LONG' if is_long else 'SHORT'} {tr.strategy}",
            }
        )
        win = tr.net_pnl_usd >= 0.0
        markers.append(
            {
                "time": exit_sec,
                "position": "aboveBar" if is_long else "belowBar",
                "color": "#38bdf8" if win else "#f59e0b",
                "shape": "circle",
                "text": f"EXIT {tr.net_pnl_usd:+.2f}",
            }
        )
    markers.sort(key=lambda m: int(m["time"]))

    return {
        "symbol": symbol,
        "timeframe": timeframe,
        "candles": candles,
        "ema_fast": ema_fast,
        "vwap": vwap,
        "markers": markers,
        "confidence": confidence,
        "note": note,
    }


def _load_bundle(models_dir: Path, name: str) -> tuple[Path, dict[str, Any]]:
    onnx_path = models_dir / f"{name}.onnx"
    meta_path = models_dir / f"{name}.meta.json"
    if not onnx_path.is_file() or not meta_path.is_file():
        raise FileNotFoundError(f"missing model artifact for `{name}` in {models_dir}")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    return onnx_path, meta


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Export Interactive Trade Replay JSON for the local dashboard."
    )
    parser.add_argument("--config-dir", type=Path, default=Path("../config"))
    parser.add_argument("--historical-dir", type=Path, default=Path("../data/historical"))
    parser.add_argument("--models-dir", type=Path, default=Path("../models/active"))
    parser.add_argument("--symbol", default="BTCUSDT")
    parser.add_argument("--limit", type=int, default=600, help="Number of trailing bars to export")
    parser.add_argument(
        "--mode",
        choices=("auto", "onnx", "baseline"),
        default="auto",
        help="Signal source for replay markers (auto prefers ONNX if present)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("../data/replay/sample_trades.json"),
    )
    args = parser.parse_args()

    cfg = load_app_config(args.config_dir)
    timeframe = cfg.strategies.data.bar_timeframe
    asset = next((a for a in cfg.assets.assets if a.symbol == args.symbol), None)
    if asset is None:
        raise SystemExit(f"symbol `{args.symbol}` not found in config/assets.yaml")

    kline_files = sorted(
        (args.historical_dir / "klines" / f"symbol={args.symbol}" / f"interval={timeframe}").glob(
            "*.parquet"
        )
    )
    if not kline_files:
        raise SystemExit(f"no kline parquet files found for {args.symbol} ({timeframe})")

    klines = pl.concat([pl.read_parquet(p) for p in kline_files]).sort("exchange_ts_ms")
    # Warm up indicators causally using trailing window before slice.
    slice_len = max(args.limit, 60)
    warmup_len = 2000
    klines_sub = klines.tail(slice_len + warmup_len)

    funding_files = sorted(
        (args.historical_dir / "fundingRate" / f"symbol={args.symbol}").glob("*.parquet")
    )
    funding_events: list[FundingEvent] = []
    if funding_files:
        fdf = pl.concat([pl.read_parquet(p) for p in funding_files]).sort("exchange_ts_ms")
        for row in fdf.iter_rows(named=True):
            funding_events.append(
                FundingEvent(
                    ts_ms=int(row["exchange_ts_ms"]),
                    rate=float(row["funding_rate"]),
                    interval_hours=int(row["funding_interval_hours"]),
                )
            )

    feat_engine = IncrementalFeatureEngine.from_strategies_config(cfg.strategies)
    bars_all, feats_all = _build_bars_and_features(klines_sub, funding_events, feat_engine)
    bars = bars_all[-slice_len:]
    feats = feats_all[-slice_len:]
    w_funding = [
        fe for fe in funding_events if bars[0].exchange_ts_ms <= fe.ts_ms <= bars[-1].close_ts_ms
    ]

    use_onnx = args.mode == "onnx" or (
        args.mode == "auto" and (args.models_dir / "trend.onnx").is_file()
    )
    conf_vals: list[float] | None = None
    if use_onnx:
        trend_onnx, trend_meta = _load_bundle(args.models_dir, "trend")
        rev_onnx, rev_meta = _load_bundle(args.models_dir, "reversal")
        reg_onnx, reg_meta = _load_bundle(args.models_dir, "regime")
        x_slice, *_ = _extract_arrays(bars, feats)
        p_trend = apply_temperature_scaling(
            run_onnx_proba(trend_onnx, x_slice),
            float(trend_meta["calibration"]["temperature"]),
        )
        p_rev = apply_temperature_scaling(
            run_onnx_proba(rev_onnx, x_slice),
            float(rev_meta["calibration"]["temperature"]),
        )
        p_reg = apply_temperature_scaling(
            run_onnx_proba(reg_onnx, x_slice),
            float(reg_meta["calibration"]["temperature"]),
        )
        conf_vals = [float(max(row[1], row[2])) for row in p_trend]
        sig_fn = _build_ai_signal_fn(
            trend_proba=p_trend,
            rev_proba=p_rev,
            regime_proba=p_reg,
            trend_thr=float(trend_meta["selected_threshold"]),
            rev_thr=float(rev_meta["selected_threshold"]),
            strategy_override=asset.strategy_override,
            trend_cfg_mult=cfg.strategies.trend.trailing_atr_mult,
            rev_cfg_mult=cfg.strategies.reversal.stop_atr_mult,
            max_hold_bars=cfg.strategies.trend.max_hold_bars,
            rev_chase_bars=cfg.strategies.reversal.post_only_max_chase,
            extreme_vol_blocks_entry=cfg.strategies.regime.extreme_volatility_blocks_entry,
        )
        source_label = "ONNX models/active"
    else:
        sig_fn = build_baseline_signal_fn(cfg.strategies, mode=asset.strategy_override)
        # Placeholder zero confidence when using rule-based baseline.
        conf_vals = list(np.zeros(len(bars), dtype=float))
        source_label = "rule-based baseline"

    params = BacktestParams.from_configs(
        cfg.strategies,
        cfg.risk,
        max_notional_usd=asset.max_notional_usd,
        initial_equity_usd=10_000.0,
    )
    res = run_event_driven_backtest(
        symbol=args.symbol,
        bars=bars,
        features=feats,
        funding_events=w_funding,
        signal_fn=sig_fn,
        params=params,
    )

    note = (
        f"Static replay ({source_label}) | {args.symbol} {timeframe} | "
        f"{len(bars)} bars | {len(res.trades)} trades | "
        "Re-run export_replay to refresh (not live-streaming)."
    )
    payload = build_replay_payload(
        symbol=args.symbol,
        timeframe=timeframe,
        bars=bars,
        features=feats,
        trades=res.trades,
        confidence_values=conf_vals,
        note=note,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload), encoding="utf-8")
    print(
        f"REPLAY EXPORT OK | file={args.output} | candles={len(payload['candles'])} "
        f"| markers={len(payload['markers'])} | source={source_label}"
    )


if __name__ == "__main__":
    main()
