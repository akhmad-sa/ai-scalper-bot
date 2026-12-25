//! [FUTURE] Placeholder adapter slot for MetaTrader 5 bridge (Forex / XAUUSD).
//!
//! Not active in MVP (see DRP 2.2 & 8 backlog).

use crate::connectors::{ExchangeAdapter, MarketEvent};

#[derive(Debug, Default)]
pub struct Mt5BridgeAdapter;

impl ExchangeAdapter for Mt5BridgeAdapter {
    fn name(&self) -> &'static str {
        "mt5_bridge_stub"
    }

    fn public_ws_url(&self, _symbols: &[String], _depth_speed_ms: u32) -> String {
        String::new()
    }

    fn market_ws_url(&self, _symbols: &[String]) -> String {
        String::new()
    }

    fn parse_message(&self, _raw_json: &str) -> Result<Option<MarketEvent>, String> {
        Err("MT5 bridge adapter is not enabled in MVP".to_string())
    }
}
