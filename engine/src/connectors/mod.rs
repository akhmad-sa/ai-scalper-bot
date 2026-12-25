//! Exchange adapter trait and normalized market events (Binance MVP; Bybit/OKX/MT5 future).

pub mod auth;
pub mod binance;
pub mod mt5_bridge;
pub mod user_stream;
pub mod ws_api;

/// Normalized market events delivered from any exchange connector.
#[derive(Debug, Clone)]
pub enum MarketEvent {
    DepthUpdate {
        symbol: String,
        exchange_ts_ms: i64,
        transaction_ts_ms: i64,
        first_update_id: u64,
        final_update_id: u64,
        prev_final_update_id: u64,
        bids: Vec<(f64, f64)>,
        asks: Vec<(f64, f64)>,
    },
    AggTrade {
        symbol: String,
        exchange_ts_ms: i64,
        transaction_ts_ms: i64,
        agg_trade_id: u64,
        price: f64,
        qty: f64,
        is_buyer_maker: bool,
    },
    MarkPrice {
        symbol: String,
        exchange_ts_ms: i64,
        mark_price: f64,
        funding_rate: f64,
        next_funding_time_ms: i64,
    },
}

/// Unified connector contract for future multi-exchange / multi-market adapters.
pub trait ExchangeAdapter: Send + Sync {
    fn name(&self) -> &'static str;
    fn public_ws_url(&self, symbols: &[String], depth_speed_ms: u32) -> String;
    fn market_ws_url(&self, symbols: &[String]) -> String;
    fn parse_message(&self, raw_json: &str) -> Result<Option<MarketEvent>, String>;
}
