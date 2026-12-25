//! Binance USD-M Futures WebSocket Order API (`ws-fapi`) request builders
//! and token-bucket order rate limiter (respecting 300 orders / 10s exchange limit).

use std::collections::{BTreeMap, VecDeque};

use serde_json::{json, Value};

use crate::connectors::auth::{AuthError, ExchangeCredentials, SigningKind};
use crate::oms::exchange_filters::SymbolFilters;

/// Sliding-window order rate limiter enforcing `max_order_rate_per_10s`.
#[derive(Debug, Clone)]
pub struct OrderRateLimiter {
    limit_per_10s: usize,
    timestamps_ms: VecDeque<i64>,
}

impl OrderRateLimiter {
    pub fn new(limit_per_10s: u32) -> Self {
        let cap = (limit_per_10s.clamp(1, 300)) as usize;
        Self {
            limit_per_10s: cap,
            timestamps_ms: VecDeque::with_capacity(cap),
        }
    }

    /// Returns `true` and records timestamp if within rate limit, `false` otherwise.
    pub fn try_acquire(&mut self, now_ms: i64) -> bool {
        let cutoff = now_ms.saturating_sub(10_000);
        while let Some(&front) = self.timestamps_ms.front() {
            if front < cutoff {
                self.timestamps_ms.pop_front();
            } else {
                break;
            }
        }
        if self.timestamps_ms.len() >= self.limit_per_10s {
            return false;
        }
        self.timestamps_ms.push_back(now_ms);
        true
    }
}

/// Parameters for `algoOrder.place` conditional stop-loss (`STOP_MARKET`, `reduceOnly=true`).
#[derive(Debug, Clone)]
pub struct AlgoStopParams {
    pub request_id: String,
    pub client_algo_id: String,
    pub symbol: String,
    pub side: String,          // "BUY" or "SELL"
    pub position_side: String, // "BOTH", "LONG", or "SHORT"
    pub trigger_price: f64,
    pub quantity: f64,
    pub working_type: String, // "MARK_PRICE" or "CONTRACT_PRICE"
    pub timestamp_ms: i64,
}

/// Build signed `session.logon` frame (Ed25519 only — see docs/EXCHANGE_NOTES.md).
pub fn build_session_logon_frame(
    request_id: &str,
    creds: &ExchangeCredentials,
    timestamp_ms: i64,
) -> Result<String, AuthError> {
    if creds.signing_kind != SigningKind::Ed25519 {
        return Err(AuthError::InvalidEd25519Key);
    }
    let mut map = BTreeMap::new();
    map.insert("apiKey".to_string(), creds.api_key().to_string());
    map.insert("timestamp".to_string(), timestamp_ms.to_string());
    let sig = creds.sign_params(&map)?;
    Ok(json!({
        "id": request_id,
        "method": "session.logon",
        "params": {
            "apiKey": creds.api_key(),
            "timestamp": timestamp_ms,
            "signature": sig,
        }
    })
    .to_string())
}

/// Build `algoOrder.place` frame for protective `STOP_MARKET` with `reduceOnly=true` (D-021).
///
/// Decimal fields are serialized as JSON strings; integer fields as JSON integers.
pub fn build_algo_stop_frame(
    p: &AlgoStopParams,
    filters: &SymbolFilters,
    creds: &ExchangeCredentials,
    session_authenticated: bool,
) -> Result<String, AuthError> {
    let trig_str = filters.format_price(p.trigger_price);
    let qty_str = filters.format_qty(p.quantity);

    let mut sign_map = BTreeMap::new();
    sign_map.insert("algoType".to_string(), "CONDITIONAL".to_string());
    sign_map.insert("clientAlgoId".to_string(), p.client_algo_id.clone());
    sign_map.insert("positionSide".to_string(), p.position_side.clone());
    sign_map.insert("quantity".to_string(), qty_str.clone());
    sign_map.insert("reduceOnly".to_string(), "true".to_string());
    sign_map.insert("side".to_string(), p.side.clone());
    sign_map.insert("symbol".to_string(), p.symbol.clone());
    sign_map.insert("timestamp".to_string(), p.timestamp_ms.to_string());
    sign_map.insert("triggerPrice".to_string(), trig_str.clone());
    sign_map.insert("type".to_string(), "STOP_MARKET".to_string());
    sign_map.insert("workingType".to_string(), p.working_type.clone());

    let mut params = json!({
        "algoType": "CONDITIONAL",
        "clientAlgoId": p.client_algo_id,
        "symbol": p.symbol,
        "side": p.side,
        "positionSide": p.position_side,
        "type": "STOP_MARKET",
        "triggerPrice": trig_str,
        "quantity": qty_str,
        "reduceOnly": "true",
        "workingType": p.working_type,
        "timestamp": p.timestamp_ms,
    });

    if !session_authenticated {
        sign_map.insert("apiKey".to_string(), creds.api_key().to_string());
        let sig = creds.sign_params(&sign_map)?;
        if let Value::Object(ref mut obj) = params {
            obj.insert(
                "apiKey".to_string(),
                Value::String(creds.api_key().to_string()),
            );
            obj.insert("signature".to_string(), Value::String(sig));
        }
    }

    Ok(json!({
        "id": p.request_id,
        "method": "algoOrder.place",
        "params": params,
    })
    .to_string())
}

/// Build `algoOrder.cancel` frame using idempotent `clientAlgoId`.
pub fn build_algo_cancel_frame(
    request_id: &str,
    symbol: &str,
    client_algo_id: &str,
    timestamp_ms: i64,
    creds: &ExchangeCredentials,
    session_authenticated: bool,
) -> Result<String, AuthError> {
    let mut sign_map = BTreeMap::new();
    sign_map.insert("clientAlgoId".to_string(), client_algo_id.to_string());
    sign_map.insert("symbol".to_string(), symbol.to_string());
    sign_map.insert("timestamp".to_string(), timestamp_ms.to_string());

    let mut params = json!({
        "symbol": symbol,
        "clientAlgoId": client_algo_id,
        "timestamp": timestamp_ms,
    });

    if !session_authenticated {
        sign_map.insert("apiKey".to_string(), creds.api_key().to_string());
        let sig = creds.sign_params(&sign_map)?;
        if let Value::Object(ref mut obj) = params {
            obj.insert(
                "apiKey".to_string(),
                Value::String(creds.api_key().to_string()),
            );
            obj.insert("signature".to_string(), Value::String(sig));
        }
    }

    Ok(json!({
        "id": request_id,
        "method": "algoOrder.cancel",
        "params": params,
    })
    .to_string())
}

/// Parameters for an emergency `MARKET` / `IOC` `reduceOnly=true` close frame.
#[derive(Debug, Clone)]
pub struct EmergencyCloseParams {
    pub request_id: String,
    pub client_order_id: String,
    pub symbol: String,
    pub close_side: String,
    pub position_side: String,
    pub order_type: String,
    pub quantity: f64,
    pub timestamp_ms: i64,
}

/// Build `order.place` emergency close frame (`MARKET` or `IOC` with `reduceOnly=true`).
pub fn build_emergency_close_frame(
    p: &EmergencyCloseParams,
    filters: &SymbolFilters,
    creds: &ExchangeCredentials,
    session_authenticated: bool,
) -> Result<String, AuthError> {
    let qty_str = filters.format_qty(p.quantity);
    let mut sign_map = BTreeMap::new();
    sign_map.insert("newClientOrderId".to_string(), p.client_order_id.clone());
    sign_map.insert("positionSide".to_string(), p.position_side.clone());
    sign_map.insert("quantity".to_string(), qty_str.clone());
    sign_map.insert("reduceOnly".to_string(), "true".to_string());
    sign_map.insert("side".to_string(), p.close_side.clone());
    sign_map.insert("symbol".to_string(), p.symbol.clone());
    sign_map.insert("timestamp".to_string(), p.timestamp_ms.to_string());
    sign_map.insert("type".to_string(), p.order_type.clone());

    let mut params = json!({
        "symbol": p.symbol,
        "side": p.close_side,
        "positionSide": p.position_side,
        "type": p.order_type,
        "quantity": qty_str,
        "reduceOnly": "true",
        "newClientOrderId": p.client_order_id,
        "timestamp": p.timestamp_ms,
    });

    if !session_authenticated {
        sign_map.insert("apiKey".to_string(), creds.api_key().to_string());
        let sig = creds.sign_params(&sign_map)?;
        if let Value::Object(ref mut obj) = params {
            obj.insert(
                "apiKey".to_string(),
                Value::String(creds.api_key().to_string()),
            );
            obj.insert("signature".to_string(), Value::String(sig));
        }
    }

    Ok(json!({
        "id": p.request_id,
        "method": "order.place",
        "params": params,
    })
    .to_string())
}
