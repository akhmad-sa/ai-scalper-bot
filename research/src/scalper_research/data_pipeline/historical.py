"""Public historical data downloader from Binance Vision (`data.binance.vision`).

Downloads USD-M Futures (`futures/um`) public archives:
- `klines` (daily or monthly)
- `aggTrades` (daily or monthly)
- `fundingRate` (monthly only on Binance Vision)

Every `.zip` archive is verified against its `.CHECKSUM` (SHA-256) before
converting to zstd-compressed Parquet.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import logging
import os
import zipfile
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import httpx
import polars as pl

from scalper_research import load_app_config
from scalper_research.data_pipeline.recorder import enabled_symbols

logger = logging.getLogger(__name__)

DEFAULT_VISION_BASE_URL = "https://data.binance.vision"

KLINE_COLUMNS = [
    "open_time",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "close_time",
    "quote_volume",
    "count",
    "taker_buy_volume",
    "taker_buy_quote_volume",
    "ignore",
]

AGG_TRADE_COLUMNS = [
    "agg_trade_id",
    "price",
    "quantity",
    "first_trade_id",
    "last_trade_id",
    "transact_time",
    "is_buyer_maker",
]

FUNDING_COLUMNS = [
    "calc_time",
    "funding_interval_hours",
    "last_funding_rate",
]


@dataclass(frozen=True)
class DownloadItem:
    dataset: str
    symbol: str
    period: str
    url: str
    checksum_url: str
    output_path: Path


def iter_dates(start: date, end: date) -> list[date]:
    if end < start:
        raise ValueError("end_date must be >= start_date")
    days = (end - start).days
    return [start + timedelta(days=i) for i in range(days + 1)]


def iter_months(start: date, end: date) -> list[tuple[int, int]]:
    if end < start:
        raise ValueError("end_date must be >= start_date")
    months: list[tuple[int, int]] = []
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        months.append((year, month))
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1
    return months


def build_kline_item(
    base_url: str, symbol: str, interval: str, year: int, month: int, output_dir: Path
) -> DownloadItem:
    sym = symbol.upper()
    period = f"{year:04d}-{month:02d}"
    rel = f"data/futures/um/monthly/klines/{sym}/{interval}/{sym}-{interval}-{period}.zip"
    url = f"{base_url.rstrip('/')}/{rel}"
    out = output_dir / "klines" / f"symbol={sym}" / f"interval={interval}" / f"{period}.parquet"
    return DownloadItem("klines", sym, period, url, f"{url}.CHECKSUM", out)


def build_funding_item(
    base_url: str, symbol: str, year: int, month: int, output_dir: Path
) -> DownloadItem:
    sym = symbol.upper()
    period = f"{year:04d}-{month:02d}"
    rel = f"data/futures/um/monthly/fundingRate/{sym}/{sym}-fundingRate-{period}.zip"
    url = f"{base_url.rstrip('/')}/{rel}"
    out = output_dir / "fundingRate" / f"symbol={sym}" / f"{period}.parquet"
    return DownloadItem("fundingRate", sym, period, url, f"{url}.CHECKSUM", out)


def build_agg_trade_daily_item(
    base_url: str, symbol: str, day: date, output_dir: Path
) -> DownloadItem:
    sym = symbol.upper()
    period = day.strftime("%Y-%m-%d")
    rel = f"data/futures/um/daily/aggTrades/{sym}/{sym}-aggTrades-{period}.zip"
    url = f"{base_url.rstrip('/')}/{rel}"
    out = output_dir / "aggTrades" / f"symbol={sym}" / f"{period}.parquet"
    return DownloadItem("aggTrades", sym, period, url, f"{url}.CHECKSUM", out)


def verify_sha256_checksum(content: bytes, checksum_text: str) -> None:
    """Verify SHA-256 digest against Binance Vision `.CHECKSUM` text content."""
    expected = checksum_text.strip().split()[0].lower()
    actual = hashlib.sha256(content).hexdigest().lower()
    if actual != expected:
        raise ValueError(f"SHA-256 mismatch: expected={expected} actual={actual}")


def csv_bytes_to_dataframe(dataset: str, csv_bytes: bytes) -> pl.DataFrame:
    """Parse Binance Vision CSV bytes (handling optional header row) into Polars DataFrame."""
    first_line = csv_bytes.split(b"\n", 1)[0].decode("utf-8", errors="ignore").strip()
    first_token = first_line.split(",", 1)[0]
    has_header = not first_token.lstrip("-").isdigit()

    if dataset == "klines":
        df = pl.read_csv(
            io.BytesIO(csv_bytes),
            has_header=has_header,
            new_columns=None if has_header else KLINE_COLUMNS,
        )
        if has_header:
            df = df.rename(dict(zip(df.columns, KLINE_COLUMNS, strict=False)))
        return df.select(
            [
                pl.col("open_time").cast(pl.Int64).alias("exchange_ts_ms"),
                pl.col("open").cast(pl.Float64),
                pl.col("high").cast(pl.Float64),
                pl.col("low").cast(pl.Float64),
                pl.col("close").cast(pl.Float64),
                pl.col("volume").cast(pl.Float64),
                pl.col("close_time").cast(pl.Int64),
                pl.col("quote_volume").cast(pl.Float64),
                pl.col("count").cast(pl.Int64),
                pl.col("taker_buy_volume").cast(pl.Float64),
                pl.col("taker_buy_quote_volume").cast(pl.Float64),
            ]
        )

    if dataset == "aggTrades":
        df = pl.read_csv(
            io.BytesIO(csv_bytes),
            has_header=has_header,
            new_columns=None if has_header else AGG_TRADE_COLUMNS,
        )
        if has_header:
            df = df.rename(dict(zip(df.columns, AGG_TRADE_COLUMNS, strict=False)))
        return df.select(
            [
                pl.col("agg_trade_id").cast(pl.Int64),
                pl.col("price").cast(pl.Float64),
                pl.col("quantity").cast(pl.Float64).alias("qty"),
                pl.col("first_trade_id").cast(pl.Int64),
                pl.col("last_trade_id").cast(pl.Int64),
                pl.col("transact_time").cast(pl.Int64).alias("exchange_ts_ms"),
                pl.col("is_buyer_maker").cast(pl.Boolean),
            ]
        )

    if dataset == "fundingRate":
        df = pl.read_csv(
            io.BytesIO(csv_bytes),
            has_header=has_header,
            new_columns=None if has_header else FUNDING_COLUMNS,
        )
        if has_header:
            df = df.rename(dict(zip(df.columns, FUNDING_COLUMNS, strict=False)))
        return df.select(
            [
                pl.col("calc_time").cast(pl.Int64).alias("exchange_ts_ms"),
                pl.col("funding_interval_hours").cast(pl.Int64),
                pl.col("last_funding_rate").cast(pl.Float64).alias("funding_rate"),
            ]
        )

    raise ValueError(f"unsupported dataset `{dataset}`")


def zip_bytes_to_parquet(dataset: str, symbol: str, zip_bytes: bytes, output_path: Path) -> int:
    """Extract CSV from zip archive, attach symbol column, and write Parquet atomically."""
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        csv_names = [name for name in zf.namelist() if name.endswith(".csv")]
        if len(csv_names) != 1:
            raise ValueError(f"expected exactly 1 CSV inside archive, found {csv_names}")
        csv_bytes = zf.read(csv_names[0])

    df = csv_bytes_to_dataframe(dataset, csv_bytes).with_columns(
        pl.lit(symbol.upper()).alias("symbol")
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_suffix(".parquet.tmp")
    df.write_parquet(tmp_path, compression="zstd")
    os.replace(tmp_path, output_path)
    return df.height


def download_item(client: httpx.Client, item: DownloadItem, *, force: bool = False) -> str:
    """Download, verify SHA-256 checksum, and save one item as Parquet."""
    if item.output_path.exists() and not force:
        logger.info("skip existing %s", item.output_path)
        return "skipped"

    zip_resp = client.get(item.url)
    if zip_resp.status_code == 404:
        logger.warning("not_found (404) %s", item.url)
        return "missing"
    zip_resp.raise_for_status()

    cs_resp = client.get(item.checksum_url)
    cs_resp.raise_for_status()
    verify_sha256_checksum(zip_resp.content, cs_resp.text)

    row_count = zip_bytes_to_parquet(item.dataset, item.symbol, zip_resp.content, item.output_path)
    logger.info("saved %s (%d rows)", item.output_path, row_count)
    return "downloaded"


def run_historical_download(
    *,
    symbols: list[str],
    output_dir: Path | str,
    timeframe: str,
    kline_start: date,
    kline_end: date,
    agg_start: date,
    agg_end: date,
    base_url: str = DEFAULT_VISION_BASE_URL,
    force: bool = False,
) -> dict[str, int]:
    """Download klines, fundingRate (monthly), and aggTrades (daily) for given symbols."""
    out = Path(output_dir)
    items: list[DownloadItem] = []

    for sym in symbols:
        for year, month in iter_months(kline_start, kline_end):
            items.append(build_kline_item(base_url, sym, timeframe, year, month, out))
            items.append(build_funding_item(base_url, sym, year, month, out))
        for day in iter_dates(agg_start, agg_end):
            items.append(build_agg_trade_daily_item(base_url, sym, day, out))

    counts = {"downloaded": 0, "skipped": 0, "missing": 0}
    with httpx.Client(timeout=120.0, follow_redirects=True) as client:
        for item in items:
            status = download_item(client, item, force=force)
            counts[status] = counts.get(status, 0) + 1
    return counts


def _parse_date(value: str) -> date:
    return date.fromisoformat(value)


def main() -> None:
    parser = argparse.ArgumentParser(description="Download public Binance Vision futures archives")
    parser.add_argument("--config-dir", default="../config")
    parser.add_argument("--output-dir", default="../data/historical")
    parser.add_argument("--symbols", default=None, help="Comma-separated override (e.g. BTCUSDT)")
    parser.add_argument("--timeframe", default=None, help="Default: config/strategies.yaml")
    parser.add_argument("--kline-start", type=_parse_date, required=True)
    parser.add_argument("--kline-end", type=_parse_date, required=True)
    parser.add_argument("--agg-start", type=_parse_date, required=True)
    parser.add_argument("--agg-end", type=_parse_date, required=True)
    parser.add_argument("--base-url", default=DEFAULT_VISION_BASE_URL)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    cfg = load_app_config(args.config_dir)
    symbols = (
        [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
        if args.symbols
        else enabled_symbols(cfg)
    )
    timeframe = args.timeframe or cfg.strategies.data.bar_timeframe

    counts = run_historical_download(
        symbols=symbols,
        output_dir=args.output_dir,
        timeframe=timeframe,
        kline_start=args.kline_start,
        kline_end=args.kline_end,
        agg_start=args.agg_start,
        agg_end=args.agg_end,
        base_url=args.base_url,
        force=args.force,
    )
    logger.info("historical_download_done symbols=%s counts=%s", symbols, counts)


if __name__ == "__main__":
    main()
