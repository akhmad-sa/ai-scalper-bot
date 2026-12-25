//! Order Management System (papertrade simulator) and `exchangeInfo` precision filters.
//!
//! No real or testnet orders are sent in P6. Fills are simulated with conservative
//! queue position for Post-Only limit orders and dynamic slippage for IOC/Market orders.

pub mod exchange_filters;
pub mod executor;
pub mod journal;
pub mod reconcile;
pub mod state_machine;

use serde::Serialize;

use crate::config::{FeeConfig, PositionMode};
use crate::features::{SignalOrderKind, SignalSide};
use crate::oms::exchange_filters::{RoundMode, SymbolFilters};

/// JSON-serializable order frame matching Binance `ws-fapi` `order.place` structure
/// (used for dry-run serialization and hot-path latency benchmarking).
#[derive(Debug, Clone, Serialize)]
pub struct OrderPayload<'a> {
    pub id: &'a str,
    pub method: &'static str,
    pub params: OrderPayloadParams<'a>,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct OrderPayloadParams<'a> {
    pub symbol: &'a str,
    pub side: &'static str,
    pub position_side: &'static str,
    #[serde(rename = "type")]
    pub order_type: &'static str,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub time_in_force: Option<&'static str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub price: Option<String>,
    pub quantity: String,
    pub new_client_order_id: &'a str,
    pub timestamp: i64,
}

/// Input parameters for constructing a quantized `order.place` payload.
#[derive(Debug, Clone, Copy)]
pub struct OrderRequest<'a> {
    pub request_id: &'a str,
    pub client_order_id: &'a str,
    pub side: SignalSide,
    pub order_kind: SignalOrderKind,
    pub position_mode: PositionMode,
    pub raw_price: f64,
    pub raw_qty: f64,
    pub timestamp_ms: i64,
}

/// Build and serialize an order frame using exact `tickSize`/`stepSize` formatting.
pub fn serialize_order_payload(
    req: &OrderRequest<'_>,
    filters: &SymbolFilters,
) -> Result<String, String> {
    let price_mode = match (req.side, req.order_kind) {
        (SignalSide::Long, SignalOrderKind::Maker) => RoundMode::Floor,
        (SignalSide::Short, SignalOrderKind::Maker) => RoundMode::Ceil,
        _ => RoundMode::Nearest,
    };
    let (price, qty) = filters
        .normalize_order(req.raw_price, req.raw_qty, price_mode)
        .map_err(|e| e.to_string())?;

    let side_str = match req.side {
        SignalSide::Long => "BUY",
        SignalSide::Short => "SELL",
    };
    let pos_side = match req.position_mode {
        PositionMode::OneWay => "BOTH",
        PositionMode::Hedge => match req.side {
            SignalSide::Long => "LONG",
            SignalSide::Short => "SHORT",
        },
    };
    let (order_type, tif, price_opt) = match req.order_kind {
        SignalOrderKind::Maker => ("LIMIT", Some("GTX"), Some(filters.format_price(price))),
        SignalOrderKind::Taker => ("LIMIT", Some("IOC"), Some(filters.format_price(price))),
    };

    let payload = OrderPayload {
        id: req.request_id,
        method: "order.place",
        params: OrderPayloadParams {
            symbol: &filters.symbol,
            side: side_str,
            position_side: pos_side,
            order_type,
            time_in_force: tif,
            price: price_opt,
            quantity: filters.format_qty(qty),
            new_client_order_id: req.client_order_id,
            timestamp: req.timestamp_ms,
        },
    };
    serde_json::to_string(&payload).map_err(|e| e.to_string())
}

/// Resting simulated Post-Only limit order tracking conservative queue position.
#[derive(Debug, Clone)]
pub struct PendingPaperOrder {
    pub symbol: String,
    pub side: SignalSide,
    pub limit_price: f64,
    pub qty: f64,
    pub queue_remaining_qty: f64,
    pub remaining_ticks: u32,
}

/// Result of a simulated fill.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct PaperFill {
    pub fill_price: f64,
    pub qty: f64,
    pub fee_usd: f64,
    pub slippage_bps: f64,
}

/// Papertrade simulator implementing conservative queue position and dynamic slippage.
#[derive(Debug, Clone)]
pub struct PaperBroker {
    maker_rate: f64,
    taker_rate: f64,
    base_spread_bps: f64,
    impact_coeff: f64,
    vol_coeff: f64,
    slippage_cap_bps: f64,
    pub queue_fraction: f64,
    pub pending_order: Option<PendingPaperOrder>,
    pub fills: u64,
    pub missed_fills: u64,
    pub total_fees_usd: f64,
}

impl PaperBroker {
    pub fn new(fees: &FeeConfig, slippage_cap_bps: f64) -> Self {
        let bnb = if fees.bnb_discount_enabled { 0.9 } else { 1.0 };
        Self {
            maker_rate: (fees.maker_bps * bnb) / 10_000.0,
            taker_rate: (fees.taker_bps * bnb) / 10_000.0,
            base_spread_bps: 0.5,
            impact_coeff: 50.0,
            vol_coeff: 0.05,
            slippage_cap_bps,
            queue_fraction: 0.5,
            pending_order: None,
            fills: 0,
            missed_fills: 0,
            total_fees_usd: 0.0,
        }
    }

    pub fn dynamic_slippage_bps(&self, notional_usd: f64, quote_vol: f64, atr_bps: f64) -> f64 {
        let impact = if quote_vol > 1e-12 {
            self.impact_coeff * (notional_usd / quote_vol)
        } else {
            0.0
        };
        let raw = self.base_spread_bps * 0.5 + impact + self.vol_coeff * atr_bps.max(0.0);
        raw.min(self.slippage_cap_bps)
    }

    /// Immediately execute a simulated IOC/Market taker order with dynamic slippage.
    pub fn fill_taker(
        &mut self,
        side: SignalSide,
        ref_price: f64,
        qty: f64,
        quote_vol: f64,
        atr_bps: f64,
    ) -> PaperFill {
        let slip_bps = self.dynamic_slippage_bps(ref_price * qty, quote_vol, atr_bps);
        let mult = match side {
            SignalSide::Long => 1.0 + slip_bps / 10_000.0,
            SignalSide::Short => 1.0 - slip_bps / 10_000.0,
        };
        let fill_price = ref_price * mult;
        let fee_usd = (fill_price * qty) * self.taker_rate;
        self.fills = self.fills.saturating_add(1);
        self.total_fees_usd += fee_usd;
        PaperFill {
            fill_price,
            qty,
            fee_usd,
            slippage_bps: slip_bps,
        }
    }

    /// Queue a simulated Post-Only limit order behind `queue_fraction * level_qty`.
    pub fn submit_post_only(
        &mut self,
        symbol: String,
        side: SignalSide,
        limit_price: f64,
        qty: f64,
        level_qty: f64,
        max_wait_ticks: u32,
    ) {
        self.pending_order = Some(PendingPaperOrder {
            symbol,
            side,
            limit_price,
            qty,
            queue_remaining_qty: self.queue_fraction * level_qty.max(0.0),
            remaining_ticks: max_wait_ticks.max(1),
        });
    }

    /// Advance a resting Post-Only order using an observed trade `(price, qty, is_buyer_maker)`.
    pub fn on_trade(
        &mut self,
        trade_price: f64,
        trade_qty: f64,
        is_buyer_maker: bool,
    ) -> Option<PaperFill> {
        let order = self.pending_order.as_mut()?;
        let crossed = match order.side {
            SignalSide::Long => trade_price < order.limit_price,
            SignalSide::Short => trade_price > order.limit_price,
        };
        let same_price_opp = match order.side {
            SignalSide::Long => is_buyer_maker && (trade_price - order.limit_price).abs() <= 1e-9,
            SignalSide::Short => !is_buyer_maker && (trade_price - order.limit_price).abs() <= 1e-9,
        };
        if same_price_opp {
            order.queue_remaining_qty -= trade_qty;
        }
        if crossed || order.queue_remaining_qty <= 0.0 {
            let fill_price = order.limit_price;
            let qty = order.qty;
            let fee_usd = (fill_price * qty) * self.maker_rate;
            self.pending_order = None;
            self.fills = self.fills.saturating_add(1);
            self.total_fees_usd += fee_usd;
            return Some(PaperFill {
                fill_price,
                qty,
                fee_usd,
                slippage_bps: 0.0,
            });
        }
        if order.remaining_ticks <= 1 {
            self.pending_order = None;
            self.missed_fills = self.missed_fills.saturating_add(1);
        } else {
            order.remaining_ticks -= 1;
        }
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn post_only_queue_fills_after_queue_drained_or_missed() {
        let fees = FeeConfig {
            maker_bps: 2.0,
            taker_bps: 5.0,
            bnb_discount_enabled: false,
        };
        let mut broker = PaperBroker::new(&fees, 5.0);
        broker.submit_post_only("BTCUSDT".to_string(), SignalSide::Long, 100.0, 1.0, 10.0, 2);
        // queue ahead = 5.0
        assert!(broker.on_trade(100.0, 3.0, true).is_none());
        let fill = broker.on_trade(100.0, 2.5, true);
        assert!(fill.is_some());
        assert_eq!(broker.fills, 1);

        broker.submit_post_only("BTCUSDT".to_string(), SignalSide::Long, 100.0, 1.0, 10.0, 1);
        assert!(broker.on_trade(100.5, 1.0, false).is_none());
        assert_eq!(broker.missed_fills, 1);
    }
}
