"""Unit tests for Binance USD-M local L2 order book reconstruction."""

from scalper_research.data_pipeline.orderbook import BookState, LocalOrderBook


def _diff(
    first_u: int,
    final_u: int,
    pu: int,
    bids: list[list[str]] | None = None,
    asks: list[list[str]] | None = None,
) -> dict:
    return {
        "e": "depthUpdate",
        "E": 1_700_000_000_000,
        "T": 1_700_000_000_000,
        "s": "BTCUSDT",
        "U": first_u,
        "u": final_u,
        "pu": pu,
        "b": bids or [],
        "a": asks or [],
    }


def test_snapshot_bridge_and_live_updates() -> None:
    book = LocalOrderBook("BTCUSDT")
    book.start_buffering()

    # Old event (u < lastUpdateId=100) must be discarded.
    assert not book.handle_diff_event(_diff(90, 99, 89, bids=[["99.0", "1.0"]])).applied
    # Bridging event (95 <= 100 <= 105).
    book.handle_diff_event(_diff(95, 105, 94, bids=[["100.0", "2.5"]]))
    # Next buffered event continuing from u=105.
    book.handle_diff_event(_diff(106, 110, 105, asks=[["101.0", "0.0"], ["102.0", "3.0"]]))

    snapshot = {
        "lastUpdateId": 100,
        "bids": [["100.0", "1.0"], ["99.5", "4.0"]],
        "asks": [["101.0", "5.0"]],
    }
    res = book.apply_snapshot(snapshot)
    assert res.applied is True
    assert res.is_snapshot_sync is True
    assert book.state == BookState.SYNCED
    assert book.last_update_id == 110

    bids, asks = book.top_levels(20)
    assert bids == [(100.0, 2.5), (99.5, 4.0)]
    assert asks == [(102.0, 3.0)]  # 101.0 deleted when qty == 0.0

    # Valid sequential live update.
    live_ok = book.handle_diff_event(_diff(111, 115, 110, bids=[["100.5", "1.2"]]))
    assert live_ok.applied is True
    assert book.last_update_id == 115
    assert book.top_levels(1)[0] == [(100.5, 1.2)]


def test_sequence_gap_triggers_resync() -> None:
    book = LocalOrderBook("BTCUSDT")
    book.start_buffering()
    book.handle_diff_event(_diff(100, 105, 99, bids=[["100.0", "1.0"]]))
    assert book.apply_snapshot(
        {"lastUpdateId": 102, "bids": [["100.0", "1.0"]], "asks": [["101.0", "1.0"]]}
    ).applied

    # Gap: pu=104 != last_update_id=105.
    res = book.handle_diff_event(_diff(106, 108, 104, bids=[["100.0", "2.0"]]))
    assert res.applied is False
    assert res.needs_resync is True
    assert res.gap is not None
    assert res.gap.expected_pu == 105
    assert res.gap.actual_pu == 104
    assert book.state == BookState.BUFFERING
    assert book.buffered_count() == 1


def test_stale_snapshot_requests_resync() -> None:
    book = LocalOrderBook("BTCUSDT")
    book.start_buffering()
    book.handle_diff_event(_diff(200, 210, 199))
    res = book.apply_snapshot({"lastUpdateId": 150, "bids": [], "asks": []})
    assert res.applied is False
    assert res.needs_resync is True
    assert book.state == BookState.BUFFERING
