//! Criterion per-stage benchmark for the P6 Rust hot path.

#![allow(clippy::unwrap_used, clippy::expect_used)]

use std::path::Path;

use criterion::{black_box, criterion_group, criterion_main, Criterion};

use scalper_engine::config::{AppConfig, PositionMode};
use scalper_engine::connectors::binance::BinanceUsdmAdapter;
use scalper_engine::connectors::ExchangeAdapter;
use scalper_engine::features::{BarInput, FeatureEngine, SignalOrderKind, SignalSide};
use scalper_engine::inference::ModelSuite;
use scalper_engine::oms::exchange_filters::SymbolFilters;
use scalper_engine::oms::{serialize_order_payload, OrderRequest};
use scalper_engine::risk::{PreTradeContext, RiskManager};

fn bench_hot_path(c: &mut Criterion) {
    let manifest_dir = Path::new(env!("CARGO_MANIFEST_DIR"));
    let cfg =
        AppConfig::load_from_dir(manifest_dir.join("..").join("config")).expect("config must load");
    let adapter = BinanceUsdmAdapter::new("wss://fstream.binance.com");
    let raw_msg = r#"{"stream":"btcusdt@aggTrade","data":{"e":"aggTrade","E":1700000000100,"s":"BTCUSDT","a":1,"p":"50000.1","q":"0.25","f":1,"l":1,"T":1700000000099,"m":false}}"#;

    c.bench_function("stage_1_parse_agg_trade", |b| {
        b.iter(|| black_box(adapter.parse_message(black_box(raw_msg))))
    });

    let mut feat_engine = FeatureEngine::from_strategies_config(&cfg.strategies);
    let sample_bar = BarInput {
        exchange_ts_ms: 1_756_684_800_000,
        close_ts_ms: 1_756_684_859_999,
        open: 50_000.0,
        high: 50_050.0,
        low: 49_960.0,
        close: 50_020.0,
        volume: 85.0,
        taker_buy_volume: 48.0,
        l2_bid_qty_sum: Some(15.0),
        l2_ask_qty_sum: Some(12.0),
        open_interest: Some(100_000.0),
        funding_rate_event: Some(0.0001),
    };
    for _ in 0..60 {
        feat_engine.update(&sample_bar);
    }
    let fv = feat_engine.update(&sample_bar);
    let mut model_in = [0.0f32; 20];
    fv.write_model_input_f32(&mut model_in);

    c.bench_function("stage_2_feature_update", |b| {
        b.iter(|| black_box(feat_engine.update(black_box(&sample_bar))))
    });

    let models_dir = manifest_dir.join("..").join("models").join("active");
    if models_dir.join("trend.onnx").exists() {
        let mut suite = ModelSuite::load_active(&models_dir).expect("load active ONNX models");
        c.bench_function("stage_3_ort_inference_3models", |b| {
            b.iter(|| {
                let t = suite
                    .trend
                    .predict_proba(black_box(&model_in))
                    .expect("trend");
                let r = suite
                    .reversal
                    .predict_proba(black_box(&model_in))
                    .expect("rev");
                let g = suite
                    .regime
                    .predict_proba(black_box(&model_in))
                    .expect("reg");
                black_box((t, r, g))
            })
        });
    }

    let filters = SymbolFilters::from_exchange_info_json(
        r#"{"symbols":[{"symbol":"BTCUSDT","filters":[{"filterType":"PRICE_FILTER","minPrice":"0.10","maxPrice":"1000000.00","tickSize":"0.10"},{"filterType":"LOT_SIZE","minQty":"0.001","maxQty":"1000.000","stepSize":"0.001"},{"filterType":"MIN_NOTIONAL","notional":"5.0"}]}]}"#,
        "BTCUSDT",
    )
    .expect("filters");
    let mut risk = RiskManager::new(cfg.risk.clone());
    let ctx = PreTradeContext {
        book_synced: true,
        ws_connected: true,
        data_age_ms: 40,
        spread_bps: 0.2,
        is_extreme_volatility: false,
        extreme_volatility_blocks_entry: true,
        equity_usd: 10_000.0,
        day_start_equity_usd: 10_000.0,
        current_ts_ms: 1_756_684_859_999,
        open_positions_count: 0,
        total_open_notional_usd: 0.0,
        symbol_max_notional_usd: 1_000.0,
        entry_price: 50_020.0,
        stop_distance_price: 200.0,
    };

    c.bench_function("stage_4_risk_and_serialize", |b| {
        b.iter(|| {
            let qty = risk.check_entry(black_box(&ctx)).expect("risk ok");
            let req = OrderRequest {
                request_id: "req-1",
                client_order_id: "cid-1",
                side: SignalSide::Long,
                order_kind: SignalOrderKind::Maker,
                position_mode: PositionMode::OneWay,
                raw_price: 50_020.0,
                raw_qty: qty,
                timestamp_ms: 1_756_684_859_999,
            };
            let json = serialize_order_payload(&req, &filters).expect("serialize ok");
            black_box(json)
        })
    });
}

criterion_group!(benches, bench_hot_path);
criterion_main!(benches);
