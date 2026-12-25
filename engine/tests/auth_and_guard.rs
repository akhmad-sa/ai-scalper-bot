//! Security, host allowlist, signing, Algo Stop frame, User Data Stream, and rate-limiter tests.

#![allow(clippy::unwrap_used, clippy::expect_used)]

use std::collections::BTreeMap;

use scalper_engine::connectors::auth::{
    canonical_sorted_query, sign_hmac_sha256, validate_testnet_urls, AuthError,
    ExchangeCredentials, SigningKind,
};
use scalper_engine::connectors::user_stream::{
    build_private_ws_url, parse_user_stream_event, UserStreamEvent,
};
use scalper_engine::connectors::ws_api::{
    build_algo_stop_frame, build_emergency_close_frame, AlgoStopParams, EmergencyCloseParams,
    OrderRateLimiter,
};
use scalper_engine::oms::exchange_filters::SymbolFilters;

fn sample_filters() -> SymbolFilters {
    SymbolFilters::from_exchange_info_json(
        r#"{"symbols":[{"symbol":"BTCUSDT","filters":[{"filterType":"PRICE_FILTER","minPrice":"0.10","maxPrice":"1000000.00","tickSize":"0.10"},{"filterType":"LOT_SIZE","minQty":"0.001","maxQty":"1000.000","stepSize":"0.001"},{"filterType":"MIN_NOTIONAL","notional":"5.0"}]}]}"#,
        "BTCUSDT",
    )
    .expect("filters")
}

#[test]
fn rejects_production_hosts_and_allows_demo_testnet() {
    assert!(validate_testnet_urls(
        "https://demo-fapi.binance.com",
        "wss://demo-fstream.binance.com",
        "wss://testnet.binancefuture.com/ws-fapi/v1",
    )
    .is_ok());

    assert_eq!(
        validate_testnet_urls(
            "https://fapi.binance.com",
            "wss://demo-fstream.binance.com",
            "wss://testnet.binancefuture.com/ws-fapi/v1",
        ),
        Err(AuthError::DisallowedHost { kind: "REST" })
    );
    assert_eq!(
        validate_testnet_urls(
            "https://demo-fapi.binance.com",
            "wss://fstream.binance.com",
            "wss://testnet.binancefuture.com/ws-fapi/v1",
        ),
        Err(AuthError::DisallowedHost { kind: "WS stream" })
    );
    assert_eq!(
        validate_testnet_urls(
            "https://demo-fapi.binance.com",
            "wss://demo-fstream.binance.com",
            "wss://ws-fapi.binance.com/ws-fapi/v1",
        ),
        Err(AuthError::DisallowedHost { kind: "WS API" })
    );
}

#[test]
fn credentials_debug_redacts_secrets_and_signs_deterministically() {
    let creds = ExchangeCredentials::for_testing(
        "https://demo-fapi.binance.com",
        "wss://demo-fstream.binance.com",
        "wss://testnet.binancefuture.com/ws-fapi/v1",
        "SUPER_SECRET_KEY_VALUE",
        "SUPER_SECRET_VALUE",
        SigningKind::HmacSha256,
    )
    .expect("creds");

    let dbg = format!("{creds:?}");
    assert!(!dbg.contains("SUPER_SECRET_KEY_VALUE"));
    assert!(!dbg.contains("SUPER_SECRET_VALUE"));
    assert!(dbg.contains("[REDACTED]"));

    let mut params = BTreeMap::new();
    params.insert("symbol".to_string(), "BTCUSDT".to_string());
    params.insert("timestamp".to_string(), "1700000000000".to_string());
    params.insert("signature".to_string(), "ignored".to_string());
    let qs = canonical_sorted_query(&params);
    assert_eq!(qs, "symbol=BTCUSDT&timestamp=1700000000000");

    let sig = creds.sign_params(&params).expect("hmac");
    assert_eq!(sig, sign_hmac_sha256("SUPER_SECRET_VALUE", &qs));
    assert_eq!(sig.len(), 64);
}

#[test]
fn builds_algo_stop_reduce_only_and_emergency_close_frames() {
    let creds = ExchangeCredentials::for_testing(
        "https://demo-fapi.binance.com",
        "wss://demo-fstream.binance.com",
        "wss://testnet.binancefuture.com/ws-fapi/v1",
        "test-key",
        "test-secret",
        SigningKind::HmacSha256,
    )
    .expect("creds");
    let f = sample_filters();

    let stop_json = build_algo_stop_frame(
        &AlgoStopParams {
            request_id: "req-sl-1".to_string(),
            client_algo_id: "sl_BTCUSDT_1_stop".to_string(),
            symbol: "BTCUSDT".to_string(),
            side: "SELL".to_string(),
            position_side: "BOTH".to_string(),
            trigger_price: 49_500.0,
            quantity: 0.015,
            working_type: "MARK_PRICE".to_string(),
            timestamp_ms: 1_700_000_000_000,
        },
        &f,
        &creds,
        false,
    )
    .expect("algo stop");
    assert!(stop_json.contains("\"method\":\"algoOrder.place\""));
    assert!(stop_json.contains("\"algoType\":\"CONDITIONAL\""));
    assert!(stop_json.contains("\"type\":\"STOP_MARKET\""));
    assert!(stop_json.contains("\"reduceOnly\":\"true\""));
    assert!(stop_json.contains("\"triggerPrice\":\"49500.0\""));
    assert!(stop_json.contains("\"quantity\":\"0.015\""));
    assert!(stop_json.contains("\"signature\""));

    let close_json = build_emergency_close_frame(
        &EmergencyCloseParams {
            request_id: "req-kill-1".to_string(),
            client_order_id: "sc_BTCUSDT_2_kill".to_string(),
            symbol: "BTCUSDT".to_string(),
            close_side: "SELL".to_string(),
            position_side: "BOTH".to_string(),
            order_type: "MARKET".to_string(),
            quantity: 0.015,
            timestamp_ms: 1_700_000_000_001,
        },
        &f,
        &creds,
        true,
    )
    .expect("emergency close");
    assert!(close_json.contains("\"method\":\"order.place\""));
    assert!(close_json.contains("\"type\":\"MARKET\""));
    assert!(close_json.contains("\"reduceOnly\":\"true\""));
    assert!(!close_json.contains("\"signature\"")); // omitted after session.logon
}

#[test]
fn parses_private_user_stream_events_and_enforces_rate_limit() {
    assert_eq!(
        build_private_ws_url("wss://demo-fstream.binance.com", "abc123"),
        "wss://demo-fstream.binance.com/private/ws/abc123"
    );

    let algo = r#"{"e":"ALGO_UPDATE","E":1700000000500,"o":{"s":"BTCUSDT","caid":"sl_1","aid":42,"X":"REJECTED","rm":"invalid trigger"}}"#;
    assert!(matches!(
        parse_user_stream_event(algo).expect("parse algo"),
        Some(UserStreamEvent::AlgoUpdate { algo_id: 42, ref status, ref reject_reason, .. })
            if status == "REJECTED" && reject_reason.as_deref() == Some("invalid trigger")
    ));

    let ord = r#"{"e":"ORDER_TRADE_UPDATE","E":1700000000600,"o":{"s":"BTCUSDT","c":"sc_1","i":99,"S":"BUY","X":"PARTIALLY_FILLED","l":"0.005","z":"0.005","ap":"50000.0","n":"0.10"}}"#;
    assert!(matches!(
        parse_user_stream_event(ord).expect("parse ord"),
        Some(UserStreamEvent::OrderTradeUpdate { order_id: 99, cumulative_filled_qty, .. })
            if (cumulative_filled_qty - 0.005).abs() < 1e-12
    ));

    let acct = r#"{"e":"ACCOUNT_UPDATE","E":1700000000700,"a":{"P":[{"s":"BTCUSDT","pa":"0.015","ep":"50000.0","up":"12.5","ps":"BOTH"}]}}"#;
    assert!(matches!(
        parse_user_stream_event(acct).expect("parse acct"),
        Some(UserStreamEvent::AccountUpdate { ref positions, .. }) if positions.len() == 1
    ));

    let mut rl = OrderRateLimiter::new(2);
    assert!(rl.try_acquire(1000));
    assert!(rl.try_acquire(2000));
    assert!(!rl.try_acquire(3000));
    assert!(rl.try_acquire(11_001));
}
