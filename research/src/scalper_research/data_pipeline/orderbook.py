"""Local L2 order book reconstruction for Binance USD-M Futures diff depth streams.

Follows the official synchronization sequence verified in docs/EXCHANGE_NOTES.md:
1. Buffer incoming WebSocket `depthUpdate` events (containing `U`, `u`, `pu`).
2. Fetch REST snapshot `GET /fapi/v1/depth?symbol=<SYM>&limit=<N>` (`lastUpdateId`).
3. Discard buffered events with `u < lastUpdateId`.
4. The first applied event must bridge the snapshot: `U <= lastUpdateId <= u`.
5. Every subsequent live event must satisfy `pu == previous_u`. On any mismatch,
   reset state and trigger automatic resynchronization.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class BookState(StrEnum):
    UNSYNCED = "unsynced"
    BUFFERING = "buffering"
    SYNCED = "synced"


@dataclass(frozen=True)
class GapEvent:
    symbol: str
    expected_pu: int
    actual_pu: int
    first_update_id: int
    final_update_id: int
    reason: str


@dataclass(frozen=True)
class DepthProcessResult:
    applied: bool
    is_snapshot_sync: bool = False
    gap: GapEvent | None = None
    needs_resync: bool = False


def _apply_side(book: dict[float, float], updates: list[list[str]]) -> None:
    for level in updates:
        price = float(level[0])
        qty = float(level[1])
        if qty == 0.0:
            book.pop(price, None)
        else:
            book[price] = qty


class LocalOrderBook:
    """Maintains an in-memory L2 order book synchronized with Binance USD-M diff depth."""

    def __init__(self, symbol: str, max_buffer: int = 5000) -> None:
        self.symbol = symbol.upper()
        self.max_buffer = max_buffer
        self.state: BookState = BookState.UNSYNCED
        self.bids: dict[float, float] = {}
        self.asks: dict[float, float] = {}
        self.last_update_id: int | None = None
        self._buffer: deque[dict[str, Any]] = deque(maxlen=max_buffer)

    def start_buffering(self) -> None:
        """Reset local book and buffer incoming diff events awaiting a REST snapshot."""
        self.state = BookState.BUFFERING
        self.bids.clear()
        self.asks.clear()
        self.last_update_id = None
        self._buffer.clear()

    def apply_snapshot(self, snapshot: dict[str, Any]) -> DepthProcessResult:
        """Initialize the book from a REST depth snapshot and drain buffered events."""
        snap_id = int(snapshot["lastUpdateId"])
        new_bids = {float(p): float(q) for p, q in snapshot.get("bids", []) if float(q) > 0.0}
        new_asks = {float(p): float(q) for p, q in snapshot.get("asks", []) if float(q) > 0.0}

        remaining = [ev for ev in self._buffer if int(ev["u"]) >= snap_id]
        if not remaining:
            # Snapshot is ahead of buffered events or buffer is empty; wait/retry.
            return DepthProcessResult(applied=False, needs_resync=True)

        first = remaining[0]
        first_u_low = int(first["U"])
        first_u_high = int(first["u"])
        if not (first_u_low <= snap_id <= first_u_high):
            # Buffer already moved past snapshot (snapshot too stale) -> refetch snapshot.
            return DepthProcessResult(applied=False, needs_resync=True)

        self.bids = new_bids
        self.asks = new_asks
        _apply_side(self.bids, first.get("b", []))
        _apply_side(self.asks, first.get("a", []))
        self.last_update_id = first_u_high
        self.state = BookState.SYNCED

        for ev in remaining[1:]:
            pu = int(ev["pu"])
            if pu != self.last_update_id:
                gap = GapEvent(
                    symbol=self.symbol,
                    expected_pu=self.last_update_id,
                    actual_pu=pu,
                    first_update_id=int(ev["U"]),
                    final_update_id=int(ev["u"]),
                    reason="snapshot_buffer_sequence_gap",
                )
                self.start_buffering()
                return DepthProcessResult(applied=False, gap=gap, needs_resync=True)
            _apply_side(self.bids, ev.get("b", []))
            _apply_side(self.asks, ev.get("a", []))
            self.last_update_id = int(ev["u"])

        self._buffer.clear()
        return DepthProcessResult(applied=True, is_snapshot_sync=True)

    def handle_diff_event(self, event: dict[str, Any]) -> DepthProcessResult:
        """Process one incoming WebSocket `depthUpdate` event."""
        if self.state != BookState.SYNCED:
            if self.state == BookState.UNSYNCED:
                self.start_buffering()
            self._buffer.append(event)
            return DepthProcessResult(applied=False)

        assert self.last_update_id is not None
        pu = int(event["pu"])
        final_u = int(event["u"])
        first_u = int(event["U"])

        if final_u < self.last_update_id:
            # Stale duplicate event; ignore safely.
            return DepthProcessResult(applied=False)

        if pu != self.last_update_id:
            gap = GapEvent(
                symbol=self.symbol,
                expected_pu=self.last_update_id,
                actual_pu=pu,
                first_update_id=first_u,
                final_update_id=final_u,
                reason="live_sequence_gap",
            )
            self.start_buffering()
            self._buffer.append(event)
            return DepthProcessResult(applied=False, gap=gap, needs_resync=True)

        _apply_side(self.bids, event.get("b", []))
        _apply_side(self.asks, event.get("a", []))
        self.last_update_id = final_u
        return DepthProcessResult(applied=True)

    def top_levels(self, depth: int) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
        """Return top-N bids (descending) and asks (ascending)."""
        bids = sorted(self.bids.items(), key=lambda kv: kv[0], reverse=True)[:depth]
        asks = sorted(self.asks.items(), key=lambda kv: kv[0])[:depth]
        return bids, asks

    def buffered_count(self) -> int:
        return len(self._buffer)
