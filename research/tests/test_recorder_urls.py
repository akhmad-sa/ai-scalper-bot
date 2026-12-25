"""Unit tests for routed Binance USD-M WebSocket URLs and enabled-symbol selection."""

from pathlib import Path

from scalper_research import load_app_config
from scalper_research.data_pipeline.recorder import (
    DEFAULT_WS_STREAM_BASE_URL,
    build_market_ws_url,
    build_public_ws_url,
    enabled_symbols,
)

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


def test_enabled_symbols_follows_assets_yaml() -> None:
    cfg = load_app_config(CONFIG_DIR)
    assert enabled_symbols(cfg) == ["BTCUSDT", "ETHUSDT"]


def test_routed_websocket_urls_use_public_and_market_paths() -> None:
    syms = ["BTCUSDT", "ETHUSDT"]
    pub = build_public_ws_url(DEFAULT_WS_STREAM_BASE_URL, syms, 100)
    mkt = build_market_ws_url(DEFAULT_WS_STREAM_BASE_URL, syms)

    assert pub == (
        "wss://fstream.binance.com/public/stream?streams=btcusdt@depth@100ms/ethusdt@depth@100ms"
    )
    assert mkt == (
        "wss://fstream.binance.com/market/stream?"
        "streams=btcusdt@aggTrade/btcusdt@markPrice@1s/ethusdt@aggTrade/ethusdt@markPrice@1s"
    )
