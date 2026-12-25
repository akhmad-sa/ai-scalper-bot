//! Tests for Binance `exchangeInfo` rounding (`tickSize`, `stepSize`, `MIN_NOTIONAL`),
//! routed WebSocket URLs, and local L2 order book synchronization.

#![allow(clippy::unwrap_used, clippy::expect_used)]

use scalper_engine::config::PositionMode;
use scalper_engine::connectors::binance::{BinanceUsdmAdapter, LocalOrderBook};
use scalper_engine::connectors::ExchangeAdapter;
use scalper_engine::features::{SignalOrderKind, SignalSide};
use scalper_engine::oms::exchange_filters::{FilterError, RoundMode, SymbolFilters};
use scalper_engine::oms::{serialize_order_payload, OrderRequest};

const SAMPLE_EXCHANGE_INFO: &str = r#"{
    "symbols": [{
        "symbol": "BTCUSDT",
        "filters": [
            {"filterType": "PRICE_FILTER", "minPrice": "0.10", "maxPrice": "1000000.00", "tickSize": "0.10"},
            {"filterType": "LOT_SIZE", "minQty": "0.001", "maxQty": "1000.000", "stepSize": "0.001"},
            {"filterType": "MIN_NOTIONAL", "notional": "100.0"}
        ]
    }]
}"#;

#[test]
fn exchange_filters_round_and_validate_bounds() {
    let f = SymbolFilters::from_exchange_info_json(SAMPLE_EXCHANGE_INFO, "BTCUSDT")
        .expect("parse exchangeInfo");

    assert!((f.round_price(50_000.19, RoundMode::Floor) - 50_000.1).abs() < 1e-9);
    assert!((f.round_price(50_000.11, RoundMode::Ceil) - 50_000.2).abs() < 1e-9);
    assert!((f.round_qty_floor(0.0129) - 0.012).abs() < 1e-9);

    let (p, q) = f
        .normalize_order(50_000.19, 0.0129, RoundMode::Floor)
        .expect("valid order");
    assert_eq!(f.format_price(p), "50000.1");
    assert_eq!(f.format_qty(q), "0.012");

    let err = f.normalize_order(50_000.0, 0.001, RoundMode::Nearest);
    assert!(matches!(err, Err(FilterError::BelowMinNotional { .. })));

    let req = OrderRequest {
        request_id: "id-1",
        client_order_id: "cid-1",
        side: SignalSide::Long,
        order_kind: SignalOrderKind::Maker,
        position_mode: PositionMode::OneWay,
        raw_price: 50_000.19,
        raw_qty: 0.0129,
        timestamp_ms: 1_700_000_000_000,
    };
    let json = serialize_order_payload(&req, &f).expect("serialize payload");
    assert!(json.contains("\"timeInForce\":\"GTX\""));
    assert!(json.contains("\"positionSide\":\"BOTH\""));
    assert!(json.contains("\"price\":\"50000.1\""));
    assert!(json.contains("\"quantity\":\"0.012\""));
}

#[test]
fn adapter_routes_public_and_market_urls_and_book_detects_gap() {
    let adapter = BinanceUsdmAdapter::new("wss://fstream.binance.com");
    let syms = vec!["BTCUSDT".to_string(), "ETHUSDT".to_string()];
    assert_eq!(
        adapter.public_ws_url(&syms, 100),
        "wss://fstream.binance.com/public/stream?streams=btcusdt@depth@100ms/ethusdt@depth@100ms"
    );
    assert_eq!(
        adapter.market_ws_url(&syms),
        "wss://fstream.binance.com/market/stream?streams=btcusdt@aggTrade/btcusdt@markPrice@1s/ethusdt@aggTrade/ethusdt@markPrice@1s"
    );

    let mut book = LocalOrderBook::new(0.1);
    assert!(!book.synced);
    book.apply_snapshot(100, &[(50_000.0, 2.0)], &[(50_000.5, 1.5)]);
    assert!(book.synced);
    assert!(book.apply_diff(100, 105, &[(50_000.1, 3.0)], &[]));
    assert_eq!(book.best_bid_ask(), Some((50_000.1, 50_000.5)));
    // Sequence gap (prev_u=104 != last_update_id=105) must desync book!
    assert!(!book.apply_diff(104, 109, &[], &[]));
    assert!(!book.synced);
}
