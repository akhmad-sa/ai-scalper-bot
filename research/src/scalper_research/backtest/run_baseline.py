"""CLI runner for P3 rule-based baseline walk-forward evaluation (holdout strictly locked)."""

from __future__ import annotations

import argparse
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import polars as pl

from scalper_research import load_app_config
from scalper_research.backtest.baseline import build_baseline_signal_fn
from scalper_research.backtest.engine import (
    BacktestParams,
    FundingEvent,
    run_event_driven_backtest,
)
from scalper_research.backtest.features import BarInput, IncrementalFeatureEngine
from scalper_research.backtest.metrics import compute_metrics
from scalper_research.backtest.regimes import (
    HOLDOUT_START_MS,
    build_walk_forward_windows,
    enforce_holdout_guard,
    slice_research_pool,
)

logger = logging.getLogger(__name__)


def _load_symbol_data(
    historical_dir: Path, symbol: str, timeframe: str
) -> tuple[pl.DataFrame, list[FundingEvent]]:
    kline_files = sorted(
        (historical_dir / "klines" / f"symbol={symbol}" / f"interval={timeframe}").glob("*.parquet")
    )
    if not kline_files:
        raise FileNotFoundError(f"no kline parquet files found for {symbol} ({timeframe})")
    klines = pl.concat([pl.read_parquet(p) for p in kline_files]).sort("exchange_ts_ms")
    klines = slice_research_pool(klines, holdout_start_ms=HOLDOUT_START_MS)
    enforce_holdout_guard(klines, holdout_start_ms=HOLDOUT_START_MS, allow_holdout=False)

    funding_files = sorted((historical_dir / "fundingRate" / f"symbol={symbol}").glob("*.parquet"))
    funding_events: list[FundingEvent] = []
    if funding_files:
        fdf = pl.concat([pl.read_parquet(p) for p in funding_files]).sort("exchange_ts_ms")
        fdf = slice_research_pool(fdf, holdout_start_ms=HOLDOUT_START_MS)
        enforce_holdout_guard(fdf, holdout_start_ms=HOLDOUT_START_MS, allow_holdout=False)
        for row in fdf.iter_rows(named=True):
            funding_events.append(
                FundingEvent(
                    ts_ms=int(row["exchange_ts_ms"]),
                    rate=float(row["funding_rate"]),
                    interval_hours=int(row["funding_interval_hours"]),
                )
            )
    return klines, funding_events


def _build_bars_and_features(
    klines: pl.DataFrame,
    funding_events: list[FundingEvent],
    engine: IncrementalFeatureEngine,
) -> tuple[list[BarInput], list[dict[str, float]]]:
    bars: list[BarInput] = []
    features: list[dict[str, float]] = []
    f_idx = 0
    for row in klines.iter_rows(named=True):
        close_ts = int(row["close_time"])
        latest_funding: float | None = None
        while f_idx < len(funding_events) and funding_events[f_idx].ts_ms <= close_ts:
            latest_funding = funding_events[f_idx].rate
            f_idx += 1
        bar = BarInput(
            exchange_ts_ms=int(row["exchange_ts_ms"]),
            close_ts_ms=close_ts,
            open=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=float(row["volume"]),
            taker_buy_volume=float(row["taker_buy_volume"]),
            funding_rate_event=latest_funding,
        )
        bars.append(bar)
        features.append(engine.update(bar))
    return bars, features


def _fmt_pct(val: float | None) -> str:
    return "n/a" if val is None else f"{val * 100:.1f}%"


def _fmt_pf(val: float | None) -> str:
    return "n/a" if val is None else f"{val:.3f}"


def main() -> None:
    parser = argparse.ArgumentParser(description="Run P3 rule-based baseline backtest (no holdout)")
    parser.add_argument("--config-dir", default="../config")
    parser.add_argument("--historical-dir", default="../data/historical")
    parser.add_argument("--output-dir", default="../data/reports")
    parser.add_argument("--initial-equity", type=float, default=10_000.0)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    cfg = load_app_config(args.config_dir)
    hist_dir = Path(args.historical_dir)
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    report: dict[str, Any] = {
        "generated_at_utc": datetime.now(tz=UTC).isoformat(),
        "bar_timeframe": cfg.strategies.data.bar_timeframe,
        "holdout_locked_from_utc": "2026-11-13T00:00:00+00:00",
        "fees_bps": {
            "maker": cfg.strategies.fees.maker_bps,
            "taker": cfg.strategies.fees.taker_bps,
            "bnb_discount": cfg.strategies.fees.bnb_discount_enabled,
        },
        "symbols": {},
    }

    fees_cfg = cfg.strategies.fees
    md_lines = [
        "# P3 Baseline Rule-Based Backtest Report (Holdout Final TERKUNCI)",
        "",
        f"- Generated UTC: `{report['generated_at_utc']}`",
        f"- Bar Timeframe: `{cfg.strategies.data.bar_timeframe}`",
        "- Research Pool: `2026-09-01 .. 2026-11-12 UTC`",
        "- Holdout Locked (P5): `>= 2026-11-13 UTC` (tidak disentuh)",
        (
            f"- Fees: Maker `{fees_cfg.maker_bps}` bps / Taker `{fees_cfg.taker_bps}` bps "
            f"(BNB discount: `{fees_cfg.bnb_discount_enabled}`)"
        ),
        (
            "- Proxy Mode: `is_l2_proxy=1.0`, `is_oi_proxy=1.0` "
            "(data L2 rekaman P2 belum cukup panjang)"
        ),
        "",
    ]

    for asset in cfg.assets.assets:
        if not asset.enabled:
            continue
        sym = asset.symbol
        logger.info("running P3 baseline for %s (override=%s)", sym, asset.strategy_override)
        klines, funding_events = _load_symbol_data(hist_dir, sym, cfg.strategies.data.bar_timeframe)
        feat_engine = IncrementalFeatureEngine.from_strategies_config(cfg.strategies)
        bars, features = _build_bars_and_features(klines, funding_events, feat_engine)

        windows = build_walk_forward_windows(
            [b.exchange_ts_ms for b in bars],
            [b.close for b in bars],
            purge_bars=cfg.strategies.trend.max_hold_bars,
            embargo_bars=60,
        )
        signal_fn = build_baseline_signal_fn(cfg.strategies, mode=asset.strategy_override)

        sym_result: dict[str, Any] = {"strategy_override": asset.strategy_override, "scenarios": {}}
        for scenario_name, mult in (("normal_1x", 1), ("stress_2x", 2)):
            params = BacktestParams.from_configs(
                cfg.strategies,
                cfg.risk,
                max_notional_usd=asset.max_notional_usd,
                initial_equity_usd=args.initial_equity,
                slippage_multiplier=float(mult),
                latency_multiplier=mult,
            )

            all_trades = []
            all_missed = 0
            window_rows: list[dict[str, Any]] = []
            for win in windows:
                w_bars = bars[win.oos_start : win.oos_end]
                w_feats = features[win.oos_start : win.oos_end]
                w_funding = [
                    fe
                    for fe in funding_events
                    if w_bars[0].exchange_ts_ms <= fe.ts_ms <= w_bars[-1].close_ts_ms
                ]
                res = run_event_driven_backtest(
                    symbol=sym,
                    bars=w_bars,
                    features=w_feats,
                    funding_events=w_funding,
                    signal_fn=signal_fn,
                    params=params,
                )
                w_metrics = compute_metrics(
                    symbol=sym,
                    trades=res.trades,
                    equity_curve=res.equity_curve,
                    initial_equity_usd=args.initial_equity,
                    missed_fills=res.missed_fills,
                )
                all_trades.extend(res.trades)
                all_missed += res.missed_fills
                window_rows.append(
                    {
                        "window_id": win.window_id,
                        "regime": win.regime,
                        "start_utc": datetime.fromtimestamp(
                            win.start_ts_ms / 1000, tz=UTC
                        ).strftime("%Y-%m-%d"),
                        "end_utc": datetime.fromtimestamp(win.end_ts_ms / 1000, tz=UTC).strftime(
                            "%Y-%m-%d"
                        ),
                        "metrics": w_metrics.to_dict(),
                    }
                )

            # Build stitched equity curve across non-overlapping OOS windows (trade-level).
            stitched_eq = [args.initial_equity]
            for tr in all_trades:
                stitched_eq.append(stitched_eq[-1] + tr.net_pnl_usd)
            total_oos_days = (
                sum((w.end_ts_ms - w.start_ts_ms) for w in windows) / 86_400_000.0
                if windows
                else 1.0
            )
            trades_per_year = (len(all_trades) / max(total_oos_days, 1e-6)) * 365.0
            agg_metrics = compute_metrics(
                symbol=sym,
                trades=all_trades,
                equity_curve=stitched_eq,
                initial_equity_usd=args.initial_equity,
                missed_fills=all_missed,
                bars_per_year=max(trades_per_year, 1.0),
            )
            sym_result["scenarios"][scenario_name] = {
                "aggregate": agg_metrics.to_dict(),
                "windows": window_rows,
            }

            am = agg_metrics
            md_lines.extend(
                [
                    f"## {sym} — `{asset.strategy_override}` — `{scenario_name}`",
                    "",
                    (
                        f"- Trades: `{am.trade_count}` (missed: `{am.missed_fills}`, "
                        f"fill ratio: `{am.fill_ratio * 100:.1f}%`)"
                    ),
                    (
                        f"- Win Rate: `{am.win_rate * 100:.2f}%` | "
                        f"Profit Factor: `{_fmt_pf(am.profit_factor)}`"
                    ),
                    (
                        f"- Gross PnL: `${am.gross_pnl_usd:.2f}` | "
                        f"Fees: `${am.total_fees_usd:.2f}` | "
                        f"Funding: `${am.total_funding_usd:.2f}` | "
                        f"**Net PnL: `${am.net_pnl_usd:.2f}`**"
                    ),
                    (
                        f"- Expectancy: `${am.expectancy_usd:.4f}` / trade "
                        f"(`{am.expectancy_bps:.2f}` bps)"
                    ),
                    (
                        f"- Fee / |Gross PnL|: `{_fmt_pct(am.fee_share_of_abs_gross_pnl)}` | "
                        f"Fee / Gross Profit: `{_fmt_pct(am.fee_share_of_gross_profit)}`"
                    ),
                    (
                        f"- Max DD: `{am.max_drawdown_pct:.2f}%` | "
                        f"Avg Hold: `{am.avg_hold_minutes:.1f}` min | "
                        f"Sharpe: `{am.sharpe_ratio:.2f}` | "
                        f"Sortino: `{am.sortino_ratio:.2f}`"
                    ),
                    "",
                    (
                        "| Win | Rezim | OOS (UTC) | Trades | Win% | PF | "
                        "Gross $ | Fee $ | Fund $ | Net $ | MDD% |"
                    ),
                    (
                        "| ---: | :--- | :--- | ---: | ---: | ---: | "
                        "---: | ---: | ---: | ---: | ---: |"
                    ),
                ]
            )
            for wr in window_rows:
                m = wr["metrics"]
                md_lines.append(
                    f"| {wr['window_id']} | `{wr['regime']}` | {wr['start_utc']}..{wr['end_utc']} "
                    f"| {m['trade_count']} | {m['win_rate'] * 100:.1f}% "
                    f"| {_fmt_pf(m['profit_factor'])} "
                    f"| {m['gross_pnl_usd']:.2f} | {m['total_fees_usd']:.2f} "
                    f"| {m['total_funding_usd']:.2f} "
                    f"| {m['net_pnl_usd']:.2f} | {m['max_drawdown_pct']:.2f}% |"
                )
            md_lines.append("")

        report["symbols"][sym] = sym_result

    json_path = out_dir / "p3_baseline_report.json"
    md_path = out_dir / "p3_baseline_report.md"
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    logger.info("saved reports: %s and %s", json_path, md_path)


if __name__ == "__main__":
    main()
