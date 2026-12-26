"""Generate P9 daily shadow/paper reports with PnL, execution, drift, and backtest comparison.

Cold-path tool only (AGENTS.md #6): never run inside the live execution container.
Reports actual numbers as recorded; missing data sources are marked explicitly as `n/a`.
"""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


@dataclass
class ExecutionSummary:
    trade_count: int = 0
    missed_fills: int = 0
    fill_ratio: float | None = None
    win_rate: float | None = None
    profit_factor: float | None = None
    gross_pnl_usd: float = 0.0
    total_fees_usd: float = 0.0
    total_funding_usd: float = 0.0
    net_pnl_usd: float = 0.0
    fee_share_of_gross_profit: float | None = None
    max_drawdown_pct: float | None = None
    adverse_selection_bps_avg: float | None = None
    adverse_selection_samples: int = 0


@dataclass
class OperationalSummary:
    latency_p50_us: float | None = None
    latency_p95_us: float | None = None
    latency_p99_us: float | None = None
    rtt_p50_ms: float | None = None
    rtt_p95_ms: float | None = None
    rtt_p99_ms: float | None = None
    uptime_pct: float | None = None
    sqlite_orders_total: int | None = None
    sqlite_orders_filled: int | None = None
    sqlite_orders_rejected_or_canceled: int | None = None
    sqlite_open_positions: int | None = None
    incidents: list[str] = field(default_factory=list)


@dataclass
class FeatureDriftEntry:
    feature: str
    baseline_mean: float
    baseline_std: float
    actual_mean: float
    actual_std: float
    z_shift: float
    psi: float | None
    status: str


@dataclass
class DailyShadowReport:
    date_utc: str
    generated_at_utc: str
    trading_mode: str
    go_nogo_status: str
    execution: ExecutionSummary
    operational: OperationalSummary
    drift: list[FeatureDriftEntry]
    backtest_comparison: dict[str, Any]
    sources_used: dict[str, str]
    notes: list[str] = field(default_factory=list)


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (pct / 100.0) * (len(ordered) - 1)
    low = int(math.floor(rank))
    high = min(low + 1, len(ordered) - 1)
    frac = rank - low
    return ordered[low] + (ordered[high] - ordered[low]) * frac


def _load_records(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    if path.suffix.lower() == ".jsonl":
        out: list[dict[str, Any]] = []
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if line:
                out.append(json.loads(line))
        return out
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return [r for r in data if isinstance(r, dict)]
    if isinstance(data, dict) and isinstance(data.get("trades"), list):
        return [r for r in data["trades"] if isinstance(r, dict)]
    return []


def compute_adverse_selection_bps(
    side: str, entry_price: float, mid_after_price: float
) -> float | None:
    """Positive bps means price moved against the filled trade shortly after execution."""
    if entry_price <= 0.0 or mid_after_price <= 0.0:
        return None
    s = side.upper()
    if s in {"BUY", "LONG"}:
        return ((entry_price - mid_after_price) / entry_price) * 10_000.0
    if s in {"SELL", "SHORT"}:
        return ((mid_after_price - entry_price) / entry_price) * 10_000.0
    return None


def summarize_trades(
    trades: list[dict[str, Any]],
    initial_equity_usd: float = 10_000.0,
) -> tuple[ExecutionSummary, list[float]]:
    summary = ExecutionSummary()
    rtts_ms: list[float] = []
    if not trades:
        return summary, rtts_ms

    filled_trades: list[dict[str, Any]] = []
    missed = 0
    for tr in trades:
        if tr.get("rtt_ms") is not None:
            rtts_ms.append(float(tr["rtt_ms"]))
        if tr.get("filled", True):
            filled_trades.append(tr)
        else:
            missed += 1

    total_attempts = len(filled_trades) + missed
    summary.missed_fills = missed
    summary.fill_ratio = (len(filled_trades) / total_attempts) if total_attempts > 0 else None
    summary.trade_count = len(filled_trades)

    if not filled_trades:
        return summary, rtts_ms

    gross_profit = 0.0
    gross_loss = 0.0
    wins = 0
    adv_vals: list[float] = []
    equity = initial_equity_usd
    peak = equity
    max_dd_pct = 0.0

    for tr in filled_trades:
        gross = float(tr.get("gross_pnl_usd", 0.0))
        fee = float(tr.get("fee_usd", 0.0))
        funding = float(tr.get("funding_usd", 0.0))
        net = gross - fee + funding

        summary.gross_pnl_usd += gross
        summary.total_fees_usd += fee
        summary.total_funding_usd += funding
        summary.net_pnl_usd += net

        if gross > 0.0:
            gross_profit += gross
        elif gross < 0.0:
            gross_loss += abs(gross)

        if net > 0.0:
            wins += 1

        equity += net
        if equity > peak:
            peak = equity
        if peak > 0.0:
            dd_pct = ((peak - equity) / peak) * 100.0
            if dd_pct > max_dd_pct:
                max_dd_pct = dd_pct

        entry_p = tr.get("entry_price")
        mid_after_p = tr.get("mid_after_price")
        if entry_p is not None and mid_after_p is not None:
            adv = compute_adverse_selection_bps(
                str(tr.get("side", "")),
                float(entry_p),
                float(mid_after_p),
            )
            if adv is not None:
                adv_vals.append(adv)

    summary.win_rate = wins / len(filled_trades)
    if gross_loss > 0.0:
        summary.profit_factor = gross_profit / gross_loss
    summary.fee_share_of_gross_profit = (
        (summary.total_fees_usd / gross_profit) if gross_profit > 0.0 else None
    )
    summary.max_drawdown_pct = max_dd_pct
    if adv_vals:
        summary.adverse_selection_bps_avg = sum(adv_vals) / len(adv_vals)
        summary.adverse_selection_samples = len(adv_vals)

    return summary, rtts_ms


def _mean_std(values: list[float]) -> tuple[float, float]:
    n = len(values)
    mean = sum(values) / n
    var = sum((x - mean) ** 2 for x in values) / max(n, 1)
    return mean, math.sqrt(var)


def _compute_psi(baseline: list[float], actual: list[float], bins: int = 10) -> float | None:
    if len(baseline) < 5 or len(actual) < 5:
        return None
    lo = min(baseline)
    hi = max(baseline)
    if hi <= lo:
        return 0.0
    width = (hi - lo) / bins
    eps = 1e-6

    def _hist(vals: list[float]) -> list[float]:
        counts = [0] * bins
        for v in vals:
            idx = int((v - lo) / width)
            if idx >= bins:
                idx = bins - 1
            elif idx < 0:
                idx = 0
            counts[idx] += 1
        total = float(len(vals))
        return [max(c / total, eps) for c in counts]

    b_probs = _hist(baseline)
    a_probs = _hist(actual)
    return sum((a - b) * math.log(a / b) for a, b in zip(a_probs, b_probs, strict=True))


def compute_feature_drift(
    baseline_rows: list[dict[str, Any]],
    actual_rows: list[dict[str, Any]],
    warn_z: float = 2.0,
    drift_z: float = 3.0,
) -> list[FeatureDriftEntry]:
    if not baseline_rows or not actual_rows:
        return []
    common_keys = sorted(
        k
        for k in baseline_rows[0]
        if k in actual_rows[0]
        and isinstance(baseline_rows[0][k], (int, float))
        and not isinstance(baseline_rows[0][k], bool)
    )
    entries: list[FeatureDriftEntry] = []
    for key in common_keys:
        b_vals = [float(r[key]) for r in baseline_rows if isinstance(r.get(key), (int, float))]
        a_vals = [float(r[key]) for r in actual_rows if isinstance(r.get(key), (int, float))]
        if not b_vals or not a_vals:
            continue
        b_mean, b_std = _mean_std(b_vals)
        a_mean, a_std = _mean_std(a_vals)
        denom = b_std if b_std > 1e-12 else 1.0
        z_shift = abs(a_mean - b_mean) / denom
        psi = _compute_psi(b_vals, a_vals)
        if z_shift >= drift_z or (psi is not None and psi >= 0.25):
            status = "DRIFT"
        elif z_shift >= warn_z or (psi is not None and psi >= 0.10):
            status = "WARN"
        else:
            status = "OK"
        entries.append(
            FeatureDriftEntry(
                feature=key,
                baseline_mean=b_mean,
                baseline_std=b_std,
                actual_mean=a_mean,
                actual_std=a_std,
                z_shift=z_shift,
                psi=psi,
                status=status,
            )
        )
    return entries


def read_sqlite_summary(db_path: Path, ops: OperationalSummary) -> bool:
    if not db_path.is_file():
        return False
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "orders" in tables:
            rows = conn.execute("SELECT state, COUNT(*) FROM orders GROUP BY state").fetchall()
            counts = {str(s).upper(): int(c) for s, c in rows}
            ops.sqlite_orders_total = sum(counts.values())
            ops.sqlite_orders_filled = counts.get("FILLED", 0)
            ops.sqlite_orders_rejected_or_canceled = counts.get("REJECTED", 0) + counts.get(
                "CANCELED", 0
            )
        if "positions" in tables:
            row = conn.execute("SELECT COUNT(*) FROM positions WHERE ABS(qty) > 0").fetchone()
            ops.sqlite_open_positions = int(row[0]) if row else 0
    finally:
        conn.close()
    return True


def load_backtest_reference(report_path: Path) -> dict[str, Any]:
    if not report_path.is_file():
        return {"available": False, "source": str(report_path)}
    data = json.loads(report_path.read_text(encoding="utf-8"))
    portfolio = data.get("portfolio", {}).get("scenarios", {}).get("normal_1x", {})
    if not portfolio:
        # Fallback: compute simple summary from per-symbol normal_1x aggregates.
        symbols = data.get("symbols", {})
        if not symbols:
            return {"available": False, "source": str(report_path)}
        total_trades = 0
        total_missed = 0
        net_pnl = 0.0
        gross_pnl = 0.0
        fees = 0.0
        mdd = 0.0
        for sym_data in symbols.values():
            agg = sym_data.get("scenarios", {}).get("normal_1x", {}).get("aggregate", {})
            total_trades += int(agg.get("trade_count", 0))
            total_missed += int(agg.get("missed_fills", 0))
            net_pnl += float(agg.get("net_pnl_usd", 0.0))
            gross_pnl += float(agg.get("gross_pnl_usd", 0.0))
            fees += float(agg.get("total_fees_usd", 0.0))
            mdd = max(mdd, float(agg.get("max_drawdown_pct", 0.0)))
        attempts = total_trades + total_missed
        return {
            "available": True,
            "source": str(report_path),
            "period_utc": data.get("holdout_period_utc", "n/a"),
            "trade_count": total_trades,
            "fill_ratio": (total_trades / attempts) if attempts > 0 else None,
            "win_rate": None,
            "profit_factor": None,
            "gross_pnl_usd": gross_pnl,
            "total_fees_usd": fees,
            "net_pnl_usd": net_pnl,
            "max_drawdown_pct": mdd,
        }

    agg = portfolio.get("aggregate", portfolio)
    return {
        "available": True,
        "source": str(report_path),
        "period_utc": data.get("holdout_period_utc", "n/a"),
        "trade_count": agg.get("trade_count"),
        "fill_ratio": agg.get("fill_ratio"),
        "win_rate": agg.get("win_rate"),
        "profit_factor": agg.get("profit_factor"),
        "gross_pnl_usd": agg.get("gross_pnl_usd"),
        "total_fees_usd": agg.get("total_fees_usd"),
        "net_pnl_usd": agg.get("net_pnl_usd"),
        "max_drawdown_pct": agg.get("max_drawdown_pct"),
    }


def _fmt(val: float | None, spec: str = ".2f", suffix: str = "") -> str:
    if val is None:
        return "n/a"
    return f"{val:{spec}}{suffix}"


def _fmt_pct(val: float | None) -> str:
    if val is None:
        return "n/a"
    return f"{val * 100.0:.2f}%"


def build_report(
    date_utc: str,
    trades_file: Path | None = None,
    sqlite_db: Path | None = None,
    metrics_file: Path | None = None,
    gaps_dir: Path | None = None,
    features_baseline: Path | None = None,
    features_actual: Path | None = None,
    backtest_report: Path | None = None,
    initial_equity_usd: float = 10_000.0,
) -> DailyShadowReport:
    sources_used: dict[str, str] = {}
    notes: list[str] = []
    ops = OperationalSummary()

    # 1. Paper/testnet trades
    trades = _load_records(trades_file) if trades_file else []
    if trades_file and trades_file.is_file():
        sources_used["trades"] = f"{trades_file} ({len(trades)} rows)"
    else:
        sources_used["trades"] = "missing (no paper trade log yet)"
        notes.append("No paper trades log supplied; execution PnL fields reflect 0 trades.")

    execution, rtts_ms = summarize_trades(trades, initial_equity_usd=initial_equity_usd)
    ops.rtt_p50_ms = _percentile(rtts_ms, 50)
    ops.rtt_p95_ms = _percentile(rtts_ms, 95)
    ops.rtt_p99_ms = _percentile(rtts_ms, 99)

    # 2. Control Plane status/metrics snapshot (optional)
    trading_mode = "paper"
    if metrics_file and metrics_file.is_file():
        status = json.loads(metrics_file.read_text(encoding="utf-8"))
        trading_mode = str(status.get("mode", "paper"))
        tel = status.get("telemetry", {})
        lat = tel.get("total_latency", {})
        if lat.get("count", 0) > 0:
            ops.latency_p50_us = float(lat["p50_us"])
            ops.latency_p95_us = float(lat["p95_us"])
            ops.latency_p99_us = float(lat["p99_us"])
        if execution.trade_count == 0 and tel.get("fills", 0) > 0:
            execution.fill_ratio = float(tel.get("fill_ratio", 0.0))
            execution.missed_fills = int(tel.get("missed_fills", 0))
        if status.get("killed"):
            ops.incidents.append("Engine kill-switch latched (killed=true).")
        if tel.get("circuit_breaker_active"):
            ops.incidents.append("Risk circuit breaker active.")
        if status.get("uptime_pct") is not None:
            ops.uptime_pct = float(status["uptime_pct"])
        sources_used["metrics"] = str(metrics_file)
    else:
        sources_used["metrics"] = "missing (no /status snapshot)"

    # 3. SQLite WAL state journal
    if sqlite_db and read_sqlite_summary(sqlite_db, ops):
        sources_used["sqlite_db"] = str(sqlite_db)
    else:
        sources_used["sqlite_db"] = "missing"

    # 4. Market recorder gap reports & summary
    if gaps_dir and gaps_dir.is_dir():
        summary_file = gaps_dir / f"summary_{date_utc}.json"
        if summary_file.is_file():
            sdata = json.loads(summary_file.read_text(encoding="utf-8"))
            sources_used["recorder_summary"] = str(summary_file)
            total_events = int(sdata.get("total_events", 0))
            if total_events > 0:
                ops.incidents.append(f"Recorder gap/reconnect events on {date_utc}: {total_events}")
            disk_free = sdata.get("extra", {}).get("disk_free_pct")
            if isinstance(disk_free, (int, float)) and disk_free < 20.0:
                ops.incidents.append(f"Low disk warning in recorder summary: {disk_free:.2f}% free")
        else:
            sources_used["recorder_summary"] = f"missing for {date_utc}"

        gap_file = gaps_dir / f"gaps_{date_utc}.jsonl"
        if gap_file.is_file():
            for row in _load_records(gap_file):
                ev_type = row.get("event_type", "gap")
                sym = row.get("symbol", "n/a")
                msg = row.get("message", "")
                ops.incidents.append(f"[{ev_type}] {sym}: {msg}")
    else:
        sources_used["recorder_summary"] = "missing"

    # 5. Feature drift
    drift_entries: list[FeatureDriftEntry] = []
    if features_baseline and features_actual:
        b_rows = _load_records(features_baseline)
        a_rows = _load_records(features_actual)
        drift_entries = compute_feature_drift(b_rows, a_rows)
        sources_used["feature_drift"] = (
            f"baseline={features_baseline} ({len(b_rows)}), "
            f"actual={features_actual} ({len(a_rows)})"
        )
        drifted = [d.feature for d in drift_entries if d.status == "DRIFT"]
        if drifted:
            ops.incidents.append(f"Feature drift detected: {', '.join(drifted)}")
    else:
        sources_used["feature_drift"] = "missing (baseline or actual features not provided)"
        notes.append("Feature drift skipped because baseline/actual feature samples were absent.")

    # 6. Backtest / GO_NOGO comparison
    bt_ref = (
        load_backtest_reference(backtest_report)
        if backtest_report
        else {"available": False, "source": "none"}
    )
    sources_used["backtest_reference"] = bt_ref.get("source", "none")

    return DailyShadowReport(
        date_utc=date_utc,
        generated_at_utc=datetime.now(UTC).isoformat(),
        trading_mode=trading_mode,
        go_nogo_status="NO-GO (P5 holdout — paper/testnet only)",
        execution=execution,
        operational=ops,
        drift=drift_entries,
        backtest_comparison=bt_ref,
        sources_used=sources_used,
        notes=notes,
    )


def render_markdown(report: DailyShadowReport) -> str:
    ex = report.execution
    op = report.operational
    bt = report.backtest_comparison

    lines = [
        f"# P9 Daily Shadow Report — `{report.date_utc}`",
        "",
        f"> **Mode:** `{report.trading_mode}` | **Gate Status:** `{report.go_nogo_status}`  ",
        f"> Generated (UTC): `{report.generated_at_utc}`  ",
        "> Real-money trading remains **disabled**. Go-live decision belongs solely to the user.",
        "",
        "## 1. Paper PnL & Execution Metrics",
        "",
        "| Metric | Value |",
        "| :--- | ---: |",
        f"| Trades (filled) | `{ex.trade_count}` |",
        f"| Missed Fills | `{ex.missed_fills}` |",
        f"| Fill Ratio | `{_fmt_pct(ex.fill_ratio)}` |",
        f"| Win Rate | `{_fmt_pct(ex.win_rate)}` |",
        f"| Profit Factor | `{_fmt(ex.profit_factor, '.3f')}` |",
        f"| Gross PnL (USD) | `${ex.gross_pnl_usd:,.2f}` |",
        f"| Fees (USD) | `${ex.total_fees_usd:,.2f}` |",
        f"| Funding (USD) | `${ex.total_funding_usd:,.2f}` |",
        f"| **Net PnL (USD)** | **`${ex.net_pnl_usd:,.2f}`** |",
        f"| Fee / Gross Profit | `{_fmt_pct(ex.fee_share_of_gross_profit)}` |",
        f"| Max Drawdown | `{_fmt(ex.max_drawdown_pct, '.2f', '%')}` |",
        f"| Adverse Selection (avg bps, n={ex.adverse_selection_samples}) | "
        f"`{_fmt(ex.adverse_selection_bps_avg, '.2f', ' bps')}` |",
        "",
        "## 2. Operational Health & Incidents",
        "",
        "| Metric | Value |",
        "| :--- | ---: |",
        f"| Internal Latency p50 / p95 / p99 (µs) | "
        f"`{_fmt(op.latency_p50_us, '.1f')} / {_fmt(op.latency_p95_us, '.1f')} / "
        f"{_fmt(op.latency_p99_us, '.1f')}` |",
        f"| Exchange RTT p50 / p95 / p99 (ms) | "
        f"`{_fmt(op.rtt_p50_ms, '.2f')} / {_fmt(op.rtt_p95_ms, '.2f')} / "
        f"{_fmt(op.rtt_p99_ms, '.2f')}` |",
        f"| Uptime | `{_fmt(op.uptime_pct, '.2f', '%')}` |",
        f"| SQLite WAL Orders (total / filled / rej+cxl) | "
        f"`{op.sqlite_orders_total} / {op.sqlite_orders_filled} / "
        f"{op.sqlite_orders_rejected_or_canceled}` |",
        f"| SQLite Open Positions | `{op.sqlite_open_positions}` |",
        "",
        "**Incidents:**",
    ]
    if op.incidents:
        for inc in op.incidents:
            lines.append(f"- {inc}")
    else:
        lines.append("- None recorded.")

    lines.extend(["", "## 3. Feature Drift Monitor", ""])
    if report.drift:
        lines.extend(
            [
                "| Feature | Baseline Mean±Std | Actual Mean±Std | |z-shift| | PSI | Status |",
                "| :--- | ---: | ---: | ---: | ---: | :--- |",
            ]
        )
        for d in report.drift:
            lines.append(
                f"| `{d.feature}` | `{d.baseline_mean:.4f} ± {d.baseline_std:.4f}` | "
                f"`{d.actual_mean:.4f} ± {d.actual_std:.4f}` | "
                f"`{d.z_shift:.2f}` | `{_fmt(d.psi, '.3f')}` | **`{d.status}`** |"
            )
    else:
        lines.append("_No feature baseline/actual samples provided for this run (`n/a`)._")

    lines.extend(["", "## 4. Paper vs Backtest Expectation (P5 Holdout Reference)", ""])
    if bt.get("available"):
        lines.extend(
            [
                f"Reference: `{bt.get('source')}` (period: `{bt.get('period_utc', 'n/a')}`)",
                "",
                "| Metric | Paper (Daily) | Backtest / Holdout Ref |",
                "| :--- | ---: | ---: |",
                f"| Trades | `{ex.trade_count}` | `{bt.get('trade_count', 'n/a')}` |",
                f"| Fill Ratio | `{_fmt_pct(ex.fill_ratio)}` | "
                f"`{_fmt_pct(bt.get('fill_ratio'))}` |",
                f"| Win Rate | `{_fmt_pct(ex.win_rate)}` | `{_fmt_pct(bt.get('win_rate'))}` |",
                f"| Profit Factor | `{_fmt(ex.profit_factor, '.3f')}` | "
                f"`{_fmt(bt.get('profit_factor'), '.3f')}` |",
                f"| Gross PnL (USD) | `${ex.gross_pnl_usd:,.2f}` | "
                f"`${float(bt.get('gross_pnl_usd') or 0.0):,.2f}` |",
                f"| Fees (USD) | `${ex.total_fees_usd:,.2f}` | "
                f"`${float(bt.get('total_fees_usd') or 0.0):,.2f}` |",
                f"| Net PnL (USD) | `${ex.net_pnl_usd:,.2f}` | "
                f"`${float(bt.get('net_pnl_usd') or 0.0):,.2f}` |",
                f"| Max Drawdown | `{_fmt(ex.max_drawdown_pct, '.2f', '%')}` | "
                f"`{_fmt(bt.get('max_drawdown_pct'), '.2f', '%')}` |",
            ]
        )
    else:
        lines.append(f"_Backtest reference unavailable: `{bt.get('source', 'none')}`._")

    lines.extend(["", "## 5. Data Sources & Notes", ""])
    for key, val in report.sources_used.items():
        lines.append(f"- **{key}:** `{val}`")
    for note in report.notes:
        lines.append(f"- _Note:_ {note}")
    lines.append("")
    return "\n".join(lines)


def write_report(report: DailyShadowReport, output_dir: Path) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / f"daily_report_{report.date_utc}.json"
    md_path = output_dir / f"daily_report_{report.date_utc}.md"
    json_path.write_text(json.dumps(asdict(report), indent=2), encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    return json_path, md_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate P9 daily shadow/paper report.")
    parser.add_argument(
        "--date",
        default=datetime.now(UTC).strftime("%Y-%m-%d"),
        help="UTC date YYYY-MM-DD (default: today UTC)",
    )
    parser.add_argument("--trades-file", type=Path, default=None)
    parser.add_argument("--sqlite-db", type=Path, default=Path("data/state.db"))
    parser.add_argument("--metrics-file", type=Path, default=None)
    parser.add_argument("--gaps-dir", type=Path, default=Path("data/market/reports"))
    parser.add_argument("--features-baseline", type=Path, default=None)
    parser.add_argument("--features-actual", type=Path, default=None)
    parser.add_argument(
        "--backtest-report",
        type=Path,
        default=Path("data/reports/p5_holdout_report.json"),
    )
    parser.add_argument("--initial-equity", type=float, default=10_000.0)
    parser.add_argument("--output-dir", type=Path, default=Path("data/reports/shadow"))
    args = parser.parse_args()

    report = build_report(
        date_utc=args.date,
        trades_file=args.trades_file,
        sqlite_db=args.sqlite_db,
        metrics_file=args.metrics_file,
        gaps_dir=args.gaps_dir,
        features_baseline=args.features_baseline,
        features_actual=args.features_actual,
        backtest_report=args.backtest_report,
        initial_equity_usd=args.initial_equity,
    )
    json_path, md_path = write_report(report, args.output_dir)
    print(f"DAILY REPORT OK | json={json_path} | md={md_path}")


if __name__ == "__main__":
    main()
