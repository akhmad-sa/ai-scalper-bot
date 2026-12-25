"""Typed schemas and Parquet column definitions for recorded market data."""

from __future__ import annotations

import json
import time
from typing import Any

import pyarrow as pa


def utc_now_ns() -> int:
    """Return current UTC wall-clock timestamp in nanoseconds."""
    return time.time_ns()


DEPTH_SCHEMA = pa.schema(
    [
        ("symbol", pa.string()),
        ("exchange_ts_ms", pa.int64()),
        ("transaction_ts_ms", pa.int64()),
        ("local_recv_ts_ns", pa.int64()),
        ("first_update_id", pa.int64()),
        ("final_update_id", pa.int64()),
        ("prev_final_update_id", pa.int64()),
        ("levels", pa.int32()),
        ("bids_json", pa.string()),
        ("asks_json", pa.string()),
        ("best_bid", pa.float64()),
        ("best_ask", pa.float64()),
        ("best_bid_qty", pa.float64()),
        ("best_ask_qty", pa.float64()),
        ("is_snapshot_sync", pa.bool_()),
    ]
)

AGG_TRADE_SCHEMA = pa.schema(
    [
        ("symbol", pa.string()),
        ("exchange_ts_ms", pa.int64()),
        ("transaction_ts_ms", pa.int64()),
        ("local_recv_ts_ns", pa.int64()),
        ("agg_trade_id", pa.int64()),
        ("first_trade_id", pa.int64()),
        ("last_trade_id", pa.int64()),
        ("price", pa.float64()),
        ("qty", pa.float64()),
        ("is_buyer_maker", pa.bool_()),
    ]
)

MARK_PRICE_SCHEMA = pa.schema(
    [
        ("symbol", pa.string()),
        ("exchange_ts_ms", pa.int64()),
        ("next_funding_time_ms", pa.int64()),
        ("local_recv_ts_ns", pa.int64()),
        ("mark_price", pa.float64()),
        ("index_price", pa.float64()),
        ("estimated_settle_price", pa.float64()),
        ("funding_rate", pa.float64()),
    ]
)

OPEN_INTEREST_SCHEMA = pa.schema(
    [
        ("symbol", pa.string()),
        ("exchange_ts_ms", pa.int64()),
        ("local_recv_ts_ns", pa.int64()),
        ("open_interest", pa.float64()),
    ]
)

STREAM_SCHEMAS: dict[str, pa.Schema] = {
    "depth": DEPTH_SCHEMA,
    "agg_trade": AGG_TRADE_SCHEMA,
    "mark_price": MARK_PRICE_SCHEMA,
    "open_interest": OPEN_INTEREST_SCHEMA,
}


def make_depth_row(
    *,
    symbol: str,
    exchange_ts_ms: int,
    transaction_ts_ms: int,
    local_recv_ts_ns: int,
    first_update_id: int,
    final_update_id: int,
    prev_final_update_id: int,
    bids: list[tuple[float, float]],
    asks: list[tuple[float, float]],
    is_snapshot_sync: bool = False,
) -> dict[str, Any]:
    """Build a normalized depth row ready for Parquet/QuestDB persistence."""
    best_bid, best_bid_qty = bids[0] if bids else (None, None)
    best_ask, best_ask_qty = asks[0] if asks else (None, None)
    return {
        "symbol": symbol,
        "exchange_ts_ms": exchange_ts_ms,
        "transaction_ts_ms": transaction_ts_ms,
        "local_recv_ts_ns": local_recv_ts_ns,
        "first_update_id": first_update_id,
        "final_update_id": final_update_id,
        "prev_final_update_id": prev_final_update_id,
        "levels": max(len(bids), len(asks)),
        "bids_json": json.dumps(bids, separators=(",", ":")),
        "asks_json": json.dumps(asks, separators=(",", ":")),
        "best_bid": best_bid,
        "best_ask": best_ask,
        "best_bid_qty": best_bid_qty,
        "best_ask_qty": best_ask_qty,
        "is_snapshot_sync": is_snapshot_sync,
    }
