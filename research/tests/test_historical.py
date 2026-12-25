"""Unit tests for Binance Vision historical archive URL builder, checksum, and conversion."""

import hashlib
import io
import zipfile
from datetime import date
from pathlib import Path

import polars as pl
import pytest

from scalper_research.data_pipeline.historical import (
    DEFAULT_VISION_BASE_URL,
    build_agg_trade_daily_item,
    build_funding_item,
    build_kline_item,
    verify_sha256_checksum,
    zip_bytes_to_parquet,
)


def _make_zip(filename: str, csv_text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(filename, csv_text)
    return buf.getvalue()


def test_url_builders_match_binance_vision_layout(tmp_path: Path) -> None:
    kline = build_kline_item(DEFAULT_VISION_BASE_URL, "BTCUSDT", "1m", 2026, 9, tmp_path)
    funding = build_funding_item(DEFAULT_VISION_BASE_URL, "BTCUSDT", 2026, 9, tmp_path)
    agg = build_agg_trade_daily_item(
        DEFAULT_VISION_BASE_URL, "ETHUSDT", date(2026, 9, 15), tmp_path
    )

    assert kline.url.endswith("data/futures/um/monthly/klines/BTCUSDT/1m/BTCUSDT-1m-2026-09.zip")
    assert funding.url.endswith(
        "data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2026-09.zip"
    )
    assert agg.url.endswith(
        "data/futures/um/daily/aggTrades/ETHUSDT/ETHUSDT-aggTrades-2026-09-15.zip"
    )
    assert kline.checksum_url == f"{kline.url}.CHECKSUM"


def test_sha256_checksum_verification() -> None:
    data = b"binance-vision-archive-bytes"
    digest = hashlib.sha256(data).hexdigest()
    verify_sha256_checksum(data, f"{digest}  BTCUSDT-1m-2026-09.zip\n")

    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        verify_sha256_checksum(data, "0" * 64 + "  file.zip\n")


def test_zip_to_parquet_for_all_datasets(tmp_path: Path) -> None:
    kline_csv = (
        "open_time,open,high,low,close,volume,close_time,quote_volume,count,"
        "taker_buy_volume,taker_buy_quote_volume,ignore\n"
        "1700000000000,35000.0,35100.0,34950.0,35050.0,12.5,1700000059999,438125.0,100,6.5,227825.0,0\n"
    )
    out_kline = tmp_path / "kline.parquet"
    assert zip_bytes_to_parquet("klines", "BTCUSDT", _make_zip("k.csv", kline_csv), out_kline) == 1
    df_k = pl.read_parquet(out_kline)
    assert df_k["exchange_ts_ms"][0] == 1_700_000_000_000
    assert df_k["symbol"][0] == "BTCUSDT"

    agg_csv = "1,35000.0,0.5,10,11,1700000000100,false\n"
    out_agg = tmp_path / "agg.parquet"
    assert zip_bytes_to_parquet("aggTrades", "BTCUSDT", _make_zip("a.csv", agg_csv), out_agg) == 1
    df_a = pl.read_parquet(out_agg)
    assert df_a["agg_trade_id"][0] == 1
    assert df_a["is_buyer_maker"][0] is False

    funding_csv = "calc_time,funding_interval_hours,last_funding_rate\n1700006400000,8,0.0001\n"
    out_f = tmp_path / "funding.parquet"
    assert (
        zip_bytes_to_parquet("fundingRate", "BTCUSDT", _make_zip("f.csv", funding_csv), out_f) == 1
    )
    df_f = pl.read_parquet(out_f)
    assert df_f["funding_interval_hours"][0] == 8
    assert df_f["funding_rate"][0] == 0.0001
