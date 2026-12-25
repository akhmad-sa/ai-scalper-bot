"""Unit tests for Parquet batch writer, QuestDB ILP formatting, gap tracker, and disk monitor."""

import json
from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import pytest

from scalper_research.data_pipeline.models import make_depth_row
from scalper_research.data_pipeline.monitoring import DiskMonitor, GapTracker
from scalper_research.data_pipeline.storage import ParquetBatchWriter, _format_ilp_line


def test_parquet_writer_roundtrip_and_dual_timestamps(tmp_path: Path) -> None:
    writer = ParquetBatchWriter(tmp_path, max_batch_rows=100, flush_interval_sec=60.0)
    writer.append(
        "depth",
        make_depth_row(
            symbol="BTCUSDT",
            exchange_ts_ms=1_700_000_000_123,
            transaction_ts_ms=1_700_000_000_120,
            local_recv_ts_ns=1_700_000_000_125_000_000,
            first_update_id=10,
            final_update_id=12,
            prev_final_update_id=9,
            bids=[(95000.5, 1.25)],
            asks=[(95001.0, 0.75)],
        ),
    )
    paths = writer.close()
    assert len(paths) == 1
    assert paths[0].suffix == ".parquet"
    assert not list(tmp_path.rglob("*.tmp"))

    df = pl.read_parquet(paths[0])
    assert df.height == 1
    assert df["symbol"][0] == "BTCUSDT"
    assert df["exchange_ts_ms"][0] == 1_700_000_000_123
    assert df["transaction_ts_ms"][0] == 1_700_000_000_120
    assert df["local_recv_ts_ns"][0] == 1_700_000_000_125_000_000
    assert df["best_bid"][0] == 95000.5
    assert df["best_ask"][0] == 95001.0


def test_parquet_writer_respects_disk_pause(tmp_path: Path) -> None:
    writer = ParquetBatchWriter(tmp_path)
    writer.paused = True
    out = writer.append(
        "open_interest",
        {
            "symbol": "BTCUSDT",
            "exchange_ts_ms": 1_700_000_000_000,
            "local_recv_ts_ns": 1_700_000_000_001_000_000,
            "open_interest": 12345.6,
        },
    )
    assert out is None
    assert writer.dropped_rows_disk_pause == 1
    assert writer.close() == []


def test_ilp_formatter() -> None:
    line = _format_ilp_line(
        "agg_trade",
        {
            "symbol": "ETHUSDT",
            "exchange_ts_ms": 1000,
            "local_recv_ts_ns": 1_000_000_000,
            "price": 3200.5,
            "is_buyer_maker": True,
        },
    )
    assert line is not None
    assert line.startswith("binance_agg_trade,symbol=ETHUSDT ")
    assert "exchange_ts_ms=1000i" in line
    assert "price=3200.5" in line
    assert "is_buyer_maker=t" in line
    assert line.endswith(" 1000000000")


def test_gap_tracker_and_summary(tmp_path: Path) -> None:
    tracker = GapTracker(tmp_path / "reports")
    ts = datetime(2026, 12, 25, 1, 2, 3, tzinfo=UTC)
    tracker.record(
        "live_sequence_gap", "BTCUSDT", details={"expected_pu": 10, "actual_pu": 12}, now_utc=ts
    )
    tracker.record("ws_disconnect", "ALL", details={"tier": "market"}, now_utc=ts)
    summary_path = tracker.write_summary("2026-12-25")

    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary["total_events"] == 2
    assert summary["counts_by_type"] == {"live_sequence_gap": 1, "ws_disconnect": 1}


def test_disk_monitor_thresholds(tmp_path: Path) -> None:
    status = DiskMonitor(tmp_path).check()
    assert status.total_bytes > 0
    assert status.level in {"ok", "warn", "critical"}

    with pytest.raises(ValueError, match="thresholds"):
        DiskMonitor(tmp_path, warn_free_pct=10.0, critical_free_pct=20.0)
