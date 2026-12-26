"""Tests for P9 daily shadow report generation and feature drift checks."""

from __future__ import annotations

import json
from pathlib import Path

from scalper_research.shadow_report.daily_report import (
    build_report,
    compute_adverse_selection_bps,
    compute_feature_drift,
    summarize_trades,
    write_report,
)


def test_summarize_trades_matches_manual_math() -> None:
    trades = [
        {
            "side": "BUY",
            "filled": True,
            "gross_pnl_usd": 10.0,
            "fee_usd": 2.0,
            "funding_usd": -0.5,
            "entry_price": 100.0,
            "mid_after_price": 99.9,  # 10 bps adverse selection
            "rtt_ms": 4.0,
        },
        {
            "side": "SELL",
            "filled": True,
            "gross_pnl_usd": -4.0,
            "fee_usd": 1.0,
            "funding_usd": 0.25,
            "entry_price": 100.0,
            "mid_after_price": 100.05,  # 5 bps adverse selection
            "rtt_ms": 6.0,
        },
        {"side": "BUY", "filled": False, "rtt_ms": 5.0},
    ]

    summary, rtts = summarize_trades(trades, initial_equity_usd=1000.0)
    assert summary.trade_count == 2
    assert summary.missed_fills == 1
    assert abs((summary.fill_ratio or 0.0) - (2.0 / 3.0)) < 1e-9
    assert abs(summary.gross_pnl_usd - 6.0) < 1e-9
    assert abs(summary.total_fees_usd - 3.0) < 1e-9
    assert abs(summary.total_funding_usd - (-0.25)) < 1e-9
    assert abs(summary.net_pnl_usd - 2.75) < 1e-9
    assert abs((summary.win_rate or 0.0) - 0.5) < 1e-9
    assert abs((summary.profit_factor or 0.0) - 2.5) < 1e-9
    assert abs((summary.fee_share_of_gross_profit or 0.0) - 0.3) < 1e-9
    assert abs((summary.adverse_selection_bps_avg or 0.0) - 7.5) < 1e-9
    assert rtts == [4.0, 6.0, 5.0]
    assert abs((summary.max_drawdown_pct or 0.0) - ((4.75 / 1007.5) * 100.0)) < 1e-9

    assert abs((compute_adverse_selection_bps("BUY", 100.0, 100.1) or 0.0) - (-10.0)) < 1e-9


def test_feature_drift_flags_shifted_distribution() -> None:
    baseline = [{"obi": v * 0.01, "rsi": 50.0 + v} for v in range(-10, 11)]
    stable = [{"obi": v * 0.01, "rsi": 50.2 + v} for v in range(-10, 11)]
    shifted = [{"obi": 0.4 + v * 0.01, "rsi": 50.0 + v} for v in range(-10, 11)]

    ok_res = {e.feature: e for e in compute_feature_drift(baseline, stable)}
    assert ok_res["obi"].status == "OK"
    assert ok_res["rsi"].status == "OK"

    bad_res = {e.feature: e for e in compute_feature_drift(baseline, shifted)}
    assert bad_res["obi"].status == "DRIFT"
    assert bad_res["rsi"].status == "OK"


def test_build_and_write_report_end_to_end(tmp_path: Path) -> None:
    trades_file = tmp_path / "trades.json"
    trades_file.write_text(
        json.dumps(
            [
                {
                    "side": "BUY",
                    "filled": True,
                    "gross_pnl_usd": 5.0,
                    "fee_usd": 1.0,
                    "funding_usd": 0.0,
                    "entry_price": 90000.0,
                    "mid_after_price": 89991.0,
                    "rtt_ms": 3.5,
                }
            ]
        ),
        encoding="utf-8",
    )
    metrics_file = tmp_path / "status.json"
    metrics_file.write_text(
        json.dumps(
            {
                "mode": "paper",
                "killed": False,
                "uptime_pct": 99.9,
                "telemetry": {
                    "circuit_breaker_active": False,
                    "total_latency": {"count": 10, "p50_us": 22.0, "p95_us": 55.0, "p99_us": 90.0},
                },
            }
        ),
        encoding="utf-8",
    )
    bt_file = tmp_path / "p5.json"
    bt_file.write_text(
        json.dumps(
            {
                "holdout_period_utc": "2026-11-13 .. 2026-11-30",
                "symbols": {
                    "BTCUSDT": {
                        "scenarios": {
                            "normal_1x": {
                                "aggregate": {
                                    "trade_count": 4,
                                    "missed_fills": 1,
                                    "gross_pnl_usd": -2.99,
                                    "total_fees_usd": 2.5,
                                    "net_pnl_usd": -5.49,
                                    "max_drawdown_pct": 0.05,
                                }
                            }
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    report = build_report(
        date_utc="2026-12-26",
        trades_file=trades_file,
        metrics_file=metrics_file,
        backtest_report=bt_file,
    )
    json_path, md_path = write_report(report, tmp_path / "out")

    assert json_path.is_file()
    assert md_path.is_file()
    md_text = md_path.read_text(encoding="utf-8")
    assert "Net PnL (USD)" in md_text
    assert "Adverse Selection" in md_text
    assert "Feature Drift Monitor" in md_text
    assert "Paper vs Backtest Expectation" in md_text
    assert "NO-GO" in md_text
