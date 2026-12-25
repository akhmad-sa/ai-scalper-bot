//! Binance USD-M Futures market stream parser, routed URL builder, and local L2 order book.
//!
//! Uses routed WebSocket paths verified in `docs/EXCHANGE_NOTES.md`:
//! - `/public` for `@depth@{speed}ms`
//! - `/market` for `@aggTrade` and `@markPrice@1s`

use std::collections::BTreeMap;

use serde::Deserialize;

use crate::connectors::{ExchangeAdapter, MarketEvent};

/// Minimal-overhead Binance USD-M Futures public adapter.
#[derive(Debug, Clone)]
pub struct BinanceUsdmAdapter {
    pub ws_stream_base_url: String,
}

impl BinanceUsdmAdapter {
    pub fn new(ws_stream_base_url: impl Into<String>) -> Self {
        Self {
            ws_stream_base_url: ws_stream_base_url.into().trim_end_matches('/').to_string(),
        }
    }
}

#[derive(Deserialize)]
struct StreamEnvelope<'a> {
    #[serde(borrow)]
    data: Option<&'a serde_json::value::RawValue>,
}

fn parse_levels(val: &serde_json::Value, key: &str) -> Vec<(f64, f64)> {
    let Some(arr) = val.get(key).and_then(|v| v.as_array()) else {
        return Vec::new();
    };
    let mut out = Vec::with_capacity(arr.len());
    for pair in arr {
        if let Some(items) = pair.as_array() {
            if items.len() >= 2 {
                let p = items[0]
                    .as_str()
                    .and_then(|s| s.parse::<f64>().ok())
                    .unwrap_or(0.0);
                let q = items[1]
                    .as_str()
                    .and_then(|s| s.parse::<f64>().ok())
                    .unwrap_or(0.0);
                if p > 0.0 {
                    out.push((p, q));
                }
            }
        }
    }
    out
}

impl ExchangeAdapter for BinanceUsdmAdapter {
    fn name(&self) -> &'static str {
        "binance_usdm"
    }

    fn public_ws_url(&self, symbols: &[String], depth_speed_ms: u32) -> String {
        let streams: Vec<String> = symbols
            .iter()
            .map(|s| format!("{}@depth@{}ms", s.to_ascii_lowercase(), depth_speed_ms))
            .collect();
        format!(
            "{}/public/stream?streams={}",
            self.ws_stream_base_url,
            streams.join("/")
        )
    }

    fn market_ws_url(&self, symbols: &[String]) -> String {
        let mut streams = Vec::with_capacity(symbols.len() * 2);
        for s in symbols {
            let low = s.to_ascii_lowercase();
            streams.push(format!("{low}@aggTrade"));
            streams.push(format!("{low}@markPrice@1s"));
        }
        format!(
            "{}/market/stream?streams={}",
            self.ws_stream_base_url,
            streams.join("/")
        )
    }

    fn parse_message(&self, raw_json: &str) -> Result<Option<MarketEvent>, String> {
        let slice = match serde_json::from_str::<StreamEnvelope<'_>>(raw_json) {
            Ok(env) => env.data.map(|r| r.get()).unwrap_or(raw_json),
            Err(_) => raw_json,
        };
        let v: serde_json::Value =
            serde_json::from_str(slice).map_err(|e| format!("JSON parse error: {e}"))?;
        let Some(ev) = v.get("e").and_then(|x| x.as_str()) else {
            return Ok(None);
        };
        match ev {
            "depthUpdate" => {
                let symbol = v
                    .get("s")
                    .and_then(|x| x.as_str())
                    .ok_or_else(|| "missing `s` in depthUpdate".to_string())?
                    .to_string();
                let exchange_ts_ms = v.get("E").and_then(|x| x.as_i64()).unwrap_or(0);
                let transaction_ts_ms = v
                    .get("T")
                    .and_then(|x| x.as_i64())
                    .unwrap_or(exchange_ts_ms);
                let first_update_id = v.get("U").and_then(|x| x.as_u64()).unwrap_or(0);
                let final_update_id = v.get("u").and_then(|x| x.as_u64()).unwrap_or(0);
                let prev_final_update_id = v.get("pu").and_then(|x| x.as_u64()).unwrap_or(0);
                Ok(Some(MarketEvent::DepthUpdate {
                    symbol,
                    exchange_ts_ms,
                    transaction_ts_ms,
                    first_update_id,
                    final_update_id,
                    prev_final_update_id,
                    bids: parse_levels(&v, "b"),
                    asks: parse_levels(&v, "a"),
                }))
            }
            "aggTrade" => {
                let symbol = v
                    .get("s")
                    .and_then(|x| x.as_str())
                    .ok_or_else(|| "missing `s` in aggTrade".to_string())?
                    .to_string();
                let exchange_ts_ms = v.get("E").and_then(|x| x.as_i64()).unwrap_or(0);
                let transaction_ts_ms = v
                    .get("T")
                    .and_then(|x| x.as_i64())
                    .unwrap_or(exchange_ts_ms);
                let agg_trade_id = v.get("a").and_then(|x| x.as_u64()).unwrap_or(0);
                let price = v
                    .get("p")
                    .and_then(|x| x.as_str())
                    .and_then(|s| s.parse::<f64>().ok())
                    .ok_or_else(|| "missing/invalid `p` in aggTrade".to_string())?;
                let qty = v
                    .get("q")
                    .and_then(|x| x.as_str())
                    .and_then(|s| s.parse::<f64>().ok())
                    .ok_or_else(|| "missing/invalid `q` in aggTrade".to_string())?;
                let is_buyer_maker = v.get("m").and_then(|x| x.as_bool()).unwrap_or(false);
                Ok(Some(MarketEvent::AggTrade {
                    symbol,
                    exchange_ts_ms,
                    transaction_ts_ms,
                    agg_trade_id,
                    price,
                    qty,
                    is_buyer_maker,
                }))
            }
            "markPriceUpdate" => {
                let symbol = v
                    .get("s")
                    .and_then(|x| x.as_str())
                    .ok_or_else(|| "missing `s` in markPriceUpdate".to_string())?
                    .to_string();
                let exchange_ts_ms = v.get("E").and_then(|x| x.as_i64()).unwrap_or(0);
                let mark_price = v
                    .get("p")
                    .and_then(|x| x.as_str())
                    .and_then(|s| s.parse::<f64>().ok())
                    .unwrap_or(0.0);
                let funding_rate = v
                    .get("r")
                    .and_then(|x| x.as_str())
                    .and_then(|s| s.parse::<f64>().ok())
                    .unwrap_or(0.0);
                let next_funding_time_ms = v.get("T").and_then(|x| x.as_i64()).unwrap_or(0);
                Ok(Some(MarketEvent::MarkPrice {
                    symbol,
                    exchange_ts_ms,
                    mark_price,
                    funding_rate,
                    next_funding_time_ms,
                }))
            }
            _ => Ok(None),
        }
    }
}

/// Integer-keyed price (`price_ticks`) order book enforcing `pu == prev_u`.
#[derive(Debug, Clone)]
pub struct LocalOrderBook {
    pub synced: bool,
    pub last_update_id: u64,
    price_scale: f64,
    bids: BTreeMap<i64, f64>,
    asks: BTreeMap<i64, f64>,
}

impl LocalOrderBook {
    pub fn new(tick_size: f64) -> Self {
        let scale = if tick_size > 0.0 {
            1.0 / tick_size
        } else {
            100.0
        };
        Self {
            synced: false,
            last_update_id: 0,
            price_scale: scale,
            bids: BTreeMap::new(),
            asks: BTreeMap::new(),
        }
    }

    fn key(&self, price: f64) -> i64 {
        (price * self.price_scale).round() as i64
    }

    /// Apply a REST snapshot and mark book synchronized.
    pub fn apply_snapshot(
        &mut self,
        last_update_id: u64,
        bids: &[(f64, f64)],
        asks: &[(f64, f64)],
    ) {
        self.bids.clear();
        self.asks.clear();
        for &(p, q) in bids {
            if q > 0.0 {
                self.bids.insert(self.key(p), q);
            }
        }
        for &(p, q) in asks {
            if q > 0.0 {
                self.asks.insert(self.key(p), q);
            }
        }
        self.last_update_id = last_update_id;
        self.synced = true;
    }

    /// Apply one diff update. Returns `false` if a sequence gap desynchronized the book.
    pub fn apply_diff(
        &mut self,
        prev_u: u64,
        final_u: u64,
        bids: &[(f64, f64)],
        asks: &[(f64, f64)],
    ) -> bool {
        if !self.synced {
            return false;
        }
        if final_u < self.last_update_id {
            return true;
        }
        if prev_u != self.last_update_id {
            self.synced = false;
            return false;
        }
        for &(p, q) in bids {
            let k = self.key(p);
            if q == 0.0 {
                self.bids.remove(&k);
            } else {
                self.bids.insert(k, q);
            }
        }
        for &(p, q) in asks {
            let k = self.key(p);
            if q == 0.0 {
                self.asks.remove(&k);
            } else {
                self.asks.insert(k, q);
            }
        }
        self.last_update_id = final_u;
        true
    }

    pub fn best_bid_ask(&self) -> Option<(f64, f64)> {
        let (&bk, _) = self.bids.iter().next_back()?;
        let (&ak, _) = self.asks.iter().next()?;
        Some((bk as f64 / self.price_scale, ak as f64 / self.price_scale))
    }

    /// Sum top-`n` bid and ask quantities for real-time OBI calculation.
    pub fn top_qty_sums(&self, depth: usize) -> (f64, f64) {
        let bid_sum: f64 = self.bids.values().rev().take(depth).sum();
        let ask_sum: f64 = self.asks.values().take(depth).sum();
        (bid_sum, ask_sum)
    }
}
