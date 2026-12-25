"""Gap tracking (JSONL + daily summary) and disk-usage monitoring."""

from __future__ import annotations

import json
import logging
import shutil
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DiskStatus:
    total_bytes: int
    free_bytes: int
    free_pct: float
    level: str  # "ok" | "warn" | "critical"


class DiskMonitor:
    """Checks free disk space under `path` without ever deleting data automatically."""

    def __init__(
        self,
        path: Path | str,
        *,
        warn_free_pct: float = 20.0,
        critical_free_pct: float = 10.0,
    ) -> None:
        if not (0.0 < critical_free_pct < warn_free_pct < 100.0):
            raise ValueError("thresholds must satisfy 0 < critical_free_pct < warn_free_pct < 100")
        self.path = Path(path)
        self.warn_free_pct = warn_free_pct
        self.critical_free_pct = critical_free_pct

    def check(self) -> DiskStatus:
        target = self.path if self.path.exists() else self.path.parent
        target.mkdir(parents=True, exist_ok=True)
        usage = shutil.disk_usage(target)
        free_pct = (usage.free / usage.total * 100.0) if usage.total > 0 else 0.0
        if free_pct <= self.critical_free_pct:
            level = "critical"
        elif free_pct <= self.warn_free_pct:
            level = "warn"
        else:
            level = "ok"
        return DiskStatus(
            total_bytes=usage.total,
            free_bytes=usage.free,
            free_pct=round(free_pct, 2),
            level=level,
        )


class GapTracker:
    """Persists sequence/connection gaps to daily JSONL and builds daily summaries."""

    def __init__(self, reports_dir: Path | str) -> None:
        self.reports_dir = Path(reports_dir)
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        self._counts: dict[str, Counter[str]] = {}

    def record(
        self,
        event_type: str,
        symbol: str,
        *,
        details: dict[str, Any] | None = None,
        now_utc: datetime | None = None,
    ) -> Path:
        ts = now_utc or datetime.now(tz=UTC)
        date_str = ts.strftime("%Y-%m-%d")
        entry = {
            "ts_utc": ts.isoformat(),
            "event_type": event_type,
            "symbol": symbol,
            "details": details or {},
        }
        jsonl_path = self.reports_dir / f"gaps_{date_str}.jsonl"
        with jsonl_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, separators=(",", ":")) + "\n")

        self._counts.setdefault(date_str, Counter())[event_type] += 1
        logger.warning("gap_event type=%s symbol=%s details=%s", event_type, symbol, details or {})
        return jsonl_path

    def write_summary(
        self, date_str: str | None = None, extra: dict[str, Any] | None = None
    ) -> Path:
        target_date = date_str or datetime.now(tz=UTC).strftime("%Y-%m-%d")
        counts = dict(self._counts.get(target_date, Counter()))
        jsonl_path = self.reports_dir / f"gaps_{target_date}.jsonl"

        if not counts and jsonl_path.exists():
            counter: Counter[str] = Counter()
            for line in jsonl_path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                payload = json.loads(line)
                counter[str(payload.get("event_type", "unknown"))] += 1
            counts = dict(counter)

        summary = {
            "date_utc": target_date,
            "generated_at_utc": datetime.now(tz=UTC).isoformat(),
            "total_events": sum(counts.values()),
            "counts_by_type": counts,
            "extra": extra or {},
        }
        summary_path = self.reports_dir / f"summary_{target_date}.json"
        summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        return summary_path
