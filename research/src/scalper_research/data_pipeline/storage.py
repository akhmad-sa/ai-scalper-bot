"""Partitioned atomic Parquet writer and optional QuestDB ILP sender."""

from __future__ import annotations

import contextlib
import logging
import os
import socket
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from scalper_research.data_pipeline.models import STREAM_SCHEMAS

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class QuestDBConfig:
    """Optional QuestDB InfluxDB Line Protocol (ILP) TCP configuration."""

    enabled: bool = False
    host: str = "127.0.0.1"
    ilp_port: int = 9009
    timeout_sec: float = 1.0


def _escape_tag(value: str) -> str:
    return value.replace(" ", "\\ ").replace(",", "\\,").replace("=", "\\=")


def _escape_string_field(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _format_ilp_line(stream: str, row: dict[str, Any]) -> str | None:
    """Convert a normalized row dict into one QuestDB ILP line."""
    symbol = row.get("symbol")
    ts_ns = row.get("local_recv_ts_ns")
    if not symbol or ts_ns is None:
        return None

    fields: list[str] = []
    for key, val in row.items():
        if key in ("symbol", "local_recv_ts_ns") or val is None:
            continue
        if isinstance(val, bool):
            fields.append(f"{key}={'t' if val else 'f'}")
        elif isinstance(val, int):
            fields.append(f"{key}={val}i")
        elif isinstance(val, float):
            fields.append(f"{key}={val}")
        else:
            fields.append(f'{key}="{_escape_string_field(str(val))}"')

    if not fields:
        return None
    return f"binance_{stream},symbol={_escape_tag(str(symbol))} {','.join(fields)} {int(ts_ns)}"


class QuestDBIlpWriter:
    """Best-effort QuestDB ILP writer; failures never interrupt Parquet recording."""

    def __init__(self, config: QuestDBConfig) -> None:
        self.config = config
        self._sock: socket.socket | None = None

    def send_batch(self, stream: str, rows: list[dict[str, Any]]) -> bool:
        if not self.config.enabled or not rows:
            return False

        lines = [line for row in rows if (line := _format_ilp_line(stream, row)) is not None]
        if not lines:
            return False

        payload = ("\n".join(lines) + "\n").encode("utf-8")
        try:
            if self._sock is None:
                self._sock = socket.create_connection(
                    (self.config.host, self.config.ilp_port),
                    timeout=self.config.timeout_sec,
                )
            self._sock.sendall(payload)
            return True
        except OSError as exc:
            logger.warning("QuestDB ILP send failed (Parquet unaffected): %s", exc)
            self.close()
            return False

    def close(self) -> None:
        if self._sock is not None:
            with contextlib.suppress(OSError):
                self._sock.close()
            self._sock = None


class ParquetBatchWriter:
    """Buffers rows per (stream, symbol, UTC date) and flushes atomically to Parquet."""

    def __init__(
        self,
        output_dir: Path | str,
        *,
        max_batch_rows: int = 10_000,
        flush_interval_sec: float = 60.0,
        compression: str = "zstd",
        questdb_config: QuestDBConfig | None = None,
    ) -> None:
        self.output_dir = Path(output_dir)
        self.max_batch_rows = max_batch_rows
        self.flush_interval_sec = flush_interval_sec
        self.compression = compression
        self.questdb = QuestDBIlpWriter(questdb_config or QuestDBConfig())
        self._buffers: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        self._buffer_started_at: dict[tuple[str, str, str], float] = {}
        self._seq: int = 0
        self.paused: bool = False
        self.written_rows: int = 0
        self.dropped_rows_disk_pause: int = 0

    def append(self, stream: str, row: dict[str, Any]) -> Path | None:
        """Append one normalized row and flush immediately if batch threshold is reached."""
        if stream not in STREAM_SCHEMAS:
            raise ValueError(f"unknown stream `{stream}`")
        if self.paused:
            self.dropped_rows_disk_pause += 1
            return None

        ts_ms = int(row["exchange_ts_ms"])
        date_str = datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC).strftime("%Y-%m-%d")
        key = (stream, str(row["symbol"]), date_str)
        buf = self._buffers.setdefault(key, [])
        if key not in self._buffer_started_at:
            self._buffer_started_at[key] = time.monotonic()
        buf.append(row)

        if len(buf) >= self.max_batch_rows:
            return self._flush_key(key)
        return None

    def flush_due(self) -> list[Path]:
        """Flush buffers whose age exceeds `flush_interval_sec`."""
        now = time.monotonic()
        due_keys = [
            key
            for key, started in self._buffer_started_at.items()
            if (now - started) >= self.flush_interval_sec and self._buffers.get(key)
        ]
        paths: list[Path] = []
        for key in due_keys:
            path = self._flush_key(key)
            if path is not None:
                paths.append(path)
        return paths

    def flush_all(self) -> list[Path]:
        """Flush all non-empty buffers regardless of age."""
        paths: list[Path] = []
        for key in list(self._buffers.keys()):
            if self._buffers[key]:
                path = self._flush_key(key)
                if path is not None:
                    paths.append(path)
        return paths

    def _flush_key(self, key: tuple[str, str, str]) -> Path | None:
        rows = self._buffers.pop(key, [])
        self._buffer_started_at.pop(key, None)
        if not rows:
            return None

        stream, symbol, date_str = key
        schema = STREAM_SCHEMAS[stream]
        table = pa.Table.from_pylist(rows, schema=schema)

        part_dir = self.output_dir / stream / f"symbol={symbol}" / f"date={date_str}"
        part_dir.mkdir(parents=True, exist_ok=True)
        self._seq += 1
        stamp = datetime.now(tz=UTC).strftime("%H%M%S")
        final_path = part_dir / f"part-{stamp}-{self._seq:06d}.parquet"
        tmp_path = final_path.with_suffix(".parquet.tmp")

        pq.write_table(table, tmp_path, compression=self.compression)
        os.replace(tmp_path, final_path)

        self.written_rows += len(rows)
        self.questdb.send_batch(stream, rows)
        return final_path

    def close(self) -> list[Path]:
        paths = self.flush_all()
        self.questdb.close()
        return paths
