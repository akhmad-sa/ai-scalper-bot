"""Tests for Interactive Trade Replay JSON exporter."""

from __future__ import annotations

from dataclasses import dataclass

from scalper_research.backtest.features import BarInput
from scalper_research.shadow_report.export_replay import build_replay_payload


@dataclass
class _MockTrade:
    side: str
    strategy: str
    entry_ts_ms: int
    exit_ts_ms: int
    net_pnl_usd: float


def test_build_replay_payload_formats_lightweight_charts_schema() -> None:
    bars = [
        BarInput(
            exchange_ts_ms=1_700_000_000_000,
            close_ts_ms=1_700_000_059_999,
            open=100.0,
            high=102.0,
            low=99.0,
            close=101.0,
            volume=10.0,
            taker_buy_volume=6.0,
        ),
        BarInput(
            exchange_ts_ms=1_700_000_060_000,
            close_ts_ms=1_700_000_119_999,
            open=101.0,
            high=103.0,
            low=100.5,
            close=102.5,
            volume=12.0,
            taker_buy_volume=7.0,
        ),
    ]
    feats = [
        {"ema_fast": 100.2, "vwap": 100.0},
        {"ema_fast": 101.1, "vwap": 100.4},
    ]
    trades = [
        _MockTrade(
            side="long",
            strategy="trend",
            entry_ts_ms=1_700_000_000_000,
            exit_ts_ms=1_700_000_060_000,
            net_pnl_usd=1.25,
        )
    ]

    payload = build_replay_payload(
        symbol="BTCUSDT",
        timeframe="1m",
        bars=bars,
        features=feats,
        trades=trades,
        confidence_values=[0.41, 0.58],
        note="unit-test",
    )

    assert payload["symbol"] == "BTCUSDT"
    assert [c["time"] for c in payload["candles"]] == [1_700_000_000, 1_700_000_060]
    assert len(payload["ema_fast"]) == 2
    assert len(payload["vwap"]) == 2
    assert len(payload["confidence"]) == 2
    assert len(payload["markers"]) == 2
    assert payload["markers"][0]["shape"] == "arrowUp"
    assert payload["markers"][1]["shape"] == "circle"
