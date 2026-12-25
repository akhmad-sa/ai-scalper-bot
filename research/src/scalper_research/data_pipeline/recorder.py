"""Async public market data recorder for Binance USD-M Futures.

Uses the routed WebSocket base paths verified in docs/EXCHANGE_NOTES.md:
- `/public` for high-frequency diff depth (`@depth@{100ms|250ms|500ms}`)
- `/market` for regular market streams (`@aggTrade`, `@markPrice@1s`)

This module is strictly read-only public market data (no API keys, no orders).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import random
import signal
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import websockets

from scalper_research import AppConfig, load_app_config
from scalper_research.data_pipeline.models import make_depth_row, utc_now_ns
from scalper_research.data_pipeline.monitoring import DiskMonitor, GapTracker
from scalper_research.data_pipeline.orderbook import LocalOrderBook
from scalper_research.data_pipeline.storage import ParquetBatchWriter, QuestDBConfig

logger = logging.getLogger(__name__)

DEFAULT_REST_BASE_URL = "https://fapi.binance.com"
DEFAULT_WS_STREAM_BASE_URL = "wss://fstream.binance.com"
MAX_WS_LIFETIME_SEC = 23 * 3600  # Proactive rotation before Binance's 24h hard disconnect.


def enabled_symbols(cfg: AppConfig) -> list[str]:
    """Return all symbols marked `enabled: true` in config/assets.yaml."""
    return [entry.symbol.upper() for entry in cfg.assets.assets if entry.enabled]


def build_public_ws_url(base_ws_url: str, symbols: list[str], depth_speed_ms: int) -> str:
    """Build routed `/public` combined stream URL for diff depth updates."""
    base = base_ws_url.rstrip("/")
    streams = "/".join(f"{sym.lower()}@depth@{depth_speed_ms}ms" for sym in symbols)
    return f"{base}/public/stream?streams={streams}"


def build_market_ws_url(base_ws_url: str, symbols: list[str]) -> str:
    """Build routed `/market` combined stream URL for aggTrade and markPrice@1s."""
    base = base_ws_url.rstrip("/")
    parts: list[str] = []
    for sym in symbols:
        lower = sym.lower()
        parts.append(f"{lower}@aggTrade")
        parts.append(f"{lower}@markPrice@1s")
    return f"{base}/market/stream?streams={'/'.join(parts)}"


class MarketDataRecorder:
    """Coordinates routed WS streams, L2 snapshot sync, OI polling, and persistence."""

    def __init__(
        self,
        cfg: AppConfig,
        output_dir: Path | str,
        *,
        rest_base_url: str = DEFAULT_REST_BASE_URL,
        ws_base_url: str = DEFAULT_WS_STREAM_BASE_URL,
        flush_interval_sec: float = 60.0,
        max_batch_rows: int = 10_000,
        disk_warn_pct: float = 20.0,
        disk_critical_pct: float = 10.0,
        stale_timeout_sec: float = 30.0,
        questdb_config: QuestDBConfig | None = None,
    ) -> None:
        self.cfg = cfg
        self.symbols = enabled_symbols(cfg)
        if not self.symbols:
            raise ValueError("no symbols are enabled in config/assets.yaml")

        self.output_dir = Path(output_dir)
        self.rest_base_url = rest_base_url.rstrip("/")
        self.ws_base_url = ws_base_url.rstrip("/")
        self.depth_levels = cfg.strategies.data.orderbook_depth_levels
        self.depth_speed_ms = cfg.strategies.data.depth_update_speed_ms
        self.oi_poll_interval_sec = cfg.strategies.data.oi_poll_interval_sec
        self.stale_timeout_sec = stale_timeout_sec

        self.writer = ParquetBatchWriter(
            self.output_dir,
            max_batch_rows=max_batch_rows,
            flush_interval_sec=flush_interval_sec,
            questdb_config=questdb_config,
        )
        self.gaps = GapTracker(self.output_dir / "reports")
        self.disk = DiskMonitor(
            self.output_dir,
            warn_free_pct=disk_warn_pct,
            critical_free_pct=disk_critical_pct,
        )
        self.books: dict[str, LocalOrderBook] = {sym: LocalOrderBook(sym) for sym in self.symbols}
        self._resync_locks: dict[str, asyncio.Lock] = {sym: asyncio.Lock() for sym in self.symbols}
        self._resync_tasks: set[asyncio.Task[None]] = set()
        self._last_agg_trade_id: dict[str, int] = {}
        self._last_msg_mono: dict[str, float] = {
            "public": time.monotonic(),
            "market": time.monotonic(),
        }
        self._stop = asyncio.Event()
        self._active_date_utc = datetime.now(tz=UTC).strftime("%Y-%m-%d")

    def request_stop(self) -> None:
        self._stop.set()

    def _schedule_resync(self, client: httpx.AsyncClient, symbol: str) -> None:
        if self._stop.is_set() or self._resync_locks[symbol].locked():
            return
        task = asyncio.create_task(self._resync_book(client, symbol))
        self._resync_tasks.add(task)
        task.add_done_callback(self._resync_tasks.discard)

    async def _resync_book(self, client: httpx.AsyncClient, symbol: str) -> None:
        lock = self._resync_locks[symbol]
        if lock.locked():
            return
        async with lock:
            book = self.books[symbol]
            backoff = 1.0
            while not self._stop.is_set():
                try:
                    # Wait briefly so incoming diff events bridge the upcoming REST snapshot.
                    await asyncio.sleep(0.5)
                    resp = await client.get(
                        f"{self.rest_base_url}/fapi/v1/depth",
                        params={"symbol": symbol, "limit": 1000},
                    )
                    resp.raise_for_status()
                    snapshot = resp.json()
                    result = book.apply_snapshot(snapshot)
                    if result.applied:
                        bids, asks = book.top_levels(self.depth_levels)
                        self.writer.append(
                            "depth",
                            make_depth_row(
                                symbol=symbol,
                                exchange_ts_ms=int(time.time() * 1000),
                                transaction_ts_ms=int(time.time() * 1000),
                                local_recv_ts_ns=utc_now_ns(),
                                first_update_id=int(snapshot["lastUpdateId"]),
                                final_update_id=int(book.last_update_id or 0),
                                prev_final_update_id=0,
                                bids=bids,
                                asks=asks,
                                is_snapshot_sync=True,
                            ),
                        )
                        logger.info(
                            "orderbook_synced symbol=%s last_update_id=%s levels=%d",
                            symbol,
                            book.last_update_id,
                            self.depth_levels,
                        )
                        return
                    if result.gap is not None:
                        self.gaps.record(
                            result.gap.reason,
                            symbol,
                            details={
                                "expected_pu": result.gap.expected_pu,
                                "actual_pu": result.gap.actual_pu,
                                "U": result.gap.first_update_id,
                                "u": result.gap.final_update_id,
                            },
                        )
                except Exception as exc:  # noqa: BLE001
                    self.gaps.record(
                        "depth_snapshot_error",
                        symbol,
                        details={"error": str(exc)},
                    )
                await asyncio.sleep(backoff + random.uniform(0.0, 0.3))
                backoff = min(backoff * 2.0, 30.0)

    async def _run_public_ws(self, client: httpx.AsyncClient) -> None:
        url = build_public_ws_url(self.ws_base_url, self.symbols, self.depth_speed_ms)
        backoff = 1.0
        while not self._stop.is_set():
            connected_at = time.monotonic()
            try:
                logger.info("connecting public WS: %s", url)
                async with websockets.connect(url, ping_interval=60, ping_timeout=30) as ws:
                    backoff = 1.0
                    self._last_msg_mono["public"] = time.monotonic()
                    for sym in self.symbols:
                        self.books[sym].start_buffering()
                        self._schedule_resync(client, sym)

                    while not self._stop.is_set():
                        if (time.monotonic() - connected_at) >= MAX_WS_LIFETIME_SEC:
                            logger.info("rotating public WS before 24h limit")
                            break
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=self.stale_timeout_sec)
                        except TimeoutError:
                            self.gaps.record("ws_stale_timeout", "ALL", details={"tier": "public"})
                            break

                        recv_ns = utc_now_ns()
                        self._last_msg_mono["public"] = time.monotonic()
                        wrapper = json.loads(raw)
                        data = wrapper.get("data", wrapper)
                        if data.get("e") != "depthUpdate":
                            continue

                        sym = str(data["s"]).upper()
                        book = self.books.get(sym)
                        if book is None:
                            continue
                        res = book.handle_diff_event(data)
                        if res.gap is not None:
                            self.gaps.record(
                                res.gap.reason,
                                sym,
                                details={
                                    "expected_pu": res.gap.expected_pu,
                                    "actual_pu": res.gap.actual_pu,
                                    "U": res.gap.first_update_id,
                                    "u": res.gap.final_update_id,
                                },
                            )
                        if res.needs_resync:
                            self._schedule_resync(client, sym)
                        if res.applied:
                            bids, asks = book.top_levels(self.depth_levels)
                            self.writer.append(
                                "depth",
                                make_depth_row(
                                    symbol=sym,
                                    exchange_ts_ms=int(data["E"]),
                                    transaction_ts_ms=int(data.get("T", data["E"])),
                                    local_recv_ts_ns=recv_ns,
                                    first_update_id=int(data["U"]),
                                    final_update_id=int(data["u"]),
                                    prev_final_update_id=int(data["pu"]),
                                    bids=bids,
                                    asks=asks,
                                ),
                            )
            except Exception as exc:  # noqa: BLE001
                if not self._stop.is_set():
                    self.gaps.record(
                        "ws_disconnect",
                        "ALL",
                        details={"tier": "public", "error": str(exc)},
                    )
                    sleep_for = backoff + random.uniform(0.0, 0.5)
                    await asyncio.sleep(sleep_for)
                    backoff = min(backoff * 2.0, 60.0)

    async def _run_market_ws(self) -> None:
        url = build_market_ws_url(self.ws_base_url, self.symbols)
        backoff = 1.0
        while not self._stop.is_set():
            connected_at = time.monotonic()
            try:
                logger.info("connecting market WS: %s", url)
                async with websockets.connect(url, ping_interval=60, ping_timeout=30) as ws:
                    backoff = 1.0
                    self._last_msg_mono["market"] = time.monotonic()
                    while not self._stop.is_set():
                        if (time.monotonic() - connected_at) >= MAX_WS_LIFETIME_SEC:
                            logger.info("rotating market WS before 24h limit")
                            break
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=self.stale_timeout_sec)
                        except TimeoutError:
                            self.gaps.record("ws_stale_timeout", "ALL", details={"tier": "market"})
                            break

                        recv_ns = utc_now_ns()
                        self._last_msg_mono["market"] = time.monotonic()
                        wrapper = json.loads(raw)
                        data = wrapper.get("data", wrapper)
                        ev_type = data.get("e")

                        if ev_type == "aggTrade":
                            sym = str(data["s"]).upper()
                            agg_id = int(data["a"])
                            prev_id = self._last_agg_trade_id.get(sym)
                            if prev_id is not None and agg_id != prev_id + 1:
                                self.gaps.record(
                                    "agg_trade_id_gap",
                                    sym,
                                    details={"expected_a": prev_id + 1, "actual_a": agg_id},
                                )
                            self._last_agg_trade_id[sym] = agg_id
                            self.writer.append(
                                "agg_trade",
                                {
                                    "symbol": sym,
                                    "exchange_ts_ms": int(data["E"]),
                                    "transaction_ts_ms": int(data["T"]),
                                    "local_recv_ts_ns": recv_ns,
                                    "agg_trade_id": agg_id,
                                    "first_trade_id": int(data["f"]),
                                    "last_trade_id": int(data["l"]),
                                    "price": float(data["p"]),
                                    "qty": float(data["q"]),
                                    "is_buyer_maker": bool(data["m"]),
                                },
                            )
                        elif ev_type == "markPriceUpdate":
                            sym = str(data["s"]).upper()
                            funding_raw = data.get("r", "")
                            self.writer.append(
                                "mark_price",
                                {
                                    "symbol": sym,
                                    "exchange_ts_ms": int(data["E"]),
                                    "next_funding_time_ms": int(data.get("T", 0)),
                                    "local_recv_ts_ns": recv_ns,
                                    "mark_price": float(data["p"]),
                                    "index_price": float(data["i"]),
                                    "estimated_settle_price": float(data.get("P", 0.0)),
                                    "funding_rate": float(funding_raw) if funding_raw else 0.0,
                                },
                            )
            except Exception as exc:  # noqa: BLE001
                if not self._stop.is_set():
                    self.gaps.record(
                        "ws_disconnect",
                        "ALL",
                        details={"tier": "market", "error": str(exc)},
                    )
                    sleep_for = backoff + random.uniform(0.0, 0.5)
                    await asyncio.sleep(sleep_for)
                    backoff = min(backoff * 2.0, 60.0)

    async def _run_oi_poller(self, client: httpx.AsyncClient) -> None:
        while not self._stop.is_set():
            for sym in self.symbols:
                if self._stop.is_set():
                    return
                try:
                    resp = await client.get(
                        f"{self.rest_base_url}/fapi/v1/openInterest",
                        params={"symbol": sym},
                    )
                    resp.raise_for_status()
                    payload = resp.json()
                    recv_ns = utc_now_ns()
                    self.writer.append(
                        "open_interest",
                        {
                            "symbol": sym,
                            "exchange_ts_ms": int(payload["time"]),
                            "local_recv_ts_ns": recv_ns,
                            "open_interest": float(payload["openInterest"]),
                        },
                    )
                except Exception as exc:  # noqa: BLE001
                    self.gaps.record(
                        "oi_poll_error",
                        sym,
                        details={"error": str(exc)},
                    )
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=float(self.oi_poll_interval_sec))

    async def _run_maintenance(self) -> None:
        last_disk_check = 0.0
        while not self._stop.is_set():
            flushed = self.writer.flush_due()
            if flushed:
                logger.info(
                    "flushed %d parquet part(s); total_written_rows=%d",
                    len(flushed),
                    self.writer.written_rows,
                )

            now_mono = time.monotonic()
            if (now_mono - last_disk_check) >= 30.0:
                last_disk_check = now_mono
                status = self.disk.check()
                if status.level == "critical":
                    if not self.writer.paused:
                        self.writer.paused = True
                        self.gaps.record(
                            "disk_pause",
                            "ALL",
                            details={"free_pct": status.free_pct},
                        )
                    logger.critical(
                        "disk_critical free_pct=%.2f%% — pausing writes", status.free_pct
                    )
                elif status.level == "warn":
                    logger.warning("disk_warn free_pct=%.2f%%", status.free_pct)
                elif self.writer.paused:
                    self.writer.paused = False
                    logger.info("disk_recovered free_pct=%.2f%% — resuming writes", status.free_pct)

            current_date = datetime.now(tz=UTC).strftime("%Y-%m-%d")
            if current_date != self._active_date_utc:
                self.gaps.write_summary(
                    self._active_date_utc,
                    extra={"written_rows_cumulative": self.writer.written_rows},
                )
                self._active_date_utc = current_date

            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=5.0)

    async def run(self, duration_sec: float | None = None) -> dict[str, Any]:
        """Run all recorder tasks until stopped or `duration_sec` elapses."""
        limits = httpx.Limits(max_connections=10, max_keepalive_connections=5)
        async with httpx.AsyncClient(timeout=10.0, limits=limits) as client:
            tasks = [
                asyncio.create_task(self._run_public_ws(client)),
                asyncio.create_task(self._run_market_ws()),
                asyncio.create_task(self._run_oi_poller(client)),
                asyncio.create_task(self._run_maintenance()),
            ]

            if duration_sec is not None:
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=duration_sec)
                except TimeoutError:
                    self.request_stop()
            else:
                await self._stop.wait()

            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

            if self._resync_tasks:
                for rt in list(self._resync_tasks):
                    rt.cancel()
                await asyncio.gather(*self._resync_tasks, return_exceptions=True)

        flushed_paths = self.writer.close()
        disk_status = self.disk.check()
        summary_path = self.gaps.write_summary(
            self._active_date_utc,
            extra={
                "symbols": self.symbols,
                "written_rows": self.writer.written_rows,
                "dropped_rows_disk_pause": self.writer.dropped_rows_disk_pause,
                "flushed_on_shutdown": len(flushed_paths),
                "disk_free_pct": disk_status.free_pct,
            },
        )
        return {
            "symbols": self.symbols,
            "written_rows": self.writer.written_rows,
            "summary_path": str(summary_path),
            "disk_free_pct": disk_status.free_pct,
        }


def _questdb_config_from_env() -> QuestDBConfig:
    enabled = os.getenv("QUESTDB_ENABLED", "false").lower() in ("1", "true", "yes")
    return QuestDBConfig(
        enabled=enabled,
        host=os.getenv("QUESTDB_HOST", "127.0.0.1"),
        ilp_port=int(os.getenv("QUESTDB_ILP_PORT", "9009")),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Binance USD-M Futures public market recorder")
    parser.add_argument("--config-dir", default="../config", help="Path to config/ directory")
    parser.add_argument(
        "--output-dir", default="../data/market", help="Output root for Parquet & reports"
    )
    parser.add_argument(
        "--rest-base-url",
        default=os.getenv("BINANCE_MARKET_REST_BASE_URL", DEFAULT_REST_BASE_URL),
    )
    parser.add_argument(
        "--ws-base-url",
        default=os.getenv("BINANCE_MARKET_WS_BASE_URL", DEFAULT_WS_STREAM_BASE_URL),
    )
    parser.add_argument("--flush-interval-sec", type=float, default=60.0)
    parser.add_argument("--max-batch-rows", type=int, default=10_000)
    parser.add_argument("--duration-sec", type=float, default=None)
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    cfg = load_app_config(args.config_dir)
    recorder = MarketDataRecorder(
        cfg,
        args.output_dir,
        rest_base_url=args.rest_base_url,
        ws_base_url=args.ws_base_url,
        flush_interval_sec=args.flush_interval_sec,
        max_batch_rows=args.max_batch_rows,
        questdb_config=_questdb_config_from_env(),
    )

    async def _runner() -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, recorder.request_stop)
        return await recorder.run(duration_sec=args.duration_sec)

    result = asyncio.run(_runner())
    logger.info("recorder_stopped %s", json.dumps(result))


if __name__ == "__main__":
    main()
