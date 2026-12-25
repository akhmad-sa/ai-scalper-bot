//! Idempotent order state machine with partial fills, `-5022` reject handling,
//! bounded Post-Only (`GTX`) auto-chase, and explicit `Unknown` timeout state.

use std::collections::HashMap;

use crate::features::{SignalOrderKind, SignalSide};
use crate::oms::executor::{ExecError, OrderExecutor, PlaceOrderCmd};

/// Deterministic order lifecycle states.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum OrderState {
    PendingNew,
    New,
    PartiallyFilled,
    Filled,
    PendingCancel,
    Canceled,
    Rejected,
    Expired,
    Unknown,
}

impl OrderState {
    pub fn as_str(&self) -> &'static str {
        match self {
            Self::PendingNew => "PENDING_NEW",
            Self::New => "NEW",
            Self::PartiallyFilled => "PARTIALLY_FILLED",
            Self::Filled => "FILLED",
            Self::PendingCancel => "PENDING_CANCEL",
            Self::Canceled => "CANCELED",
            Self::Rejected => "REJECTED",
            Self::Expired => "EXPIRED",
            Self::Unknown => "UNKNOWN",
        }
    }

    pub fn from_exchange(status: &str) -> Self {
        match status {
            "NEW" => Self::New,
            "PARTIALLY_FILLED" => Self::PartiallyFilled,
            "FILLED" => Self::Filled,
            "CANCELED" => Self::Canceled,
            "REJECTED" => Self::Rejected,
            "EXPIRED" | "EXPIRED_IN_MATCH" => Self::Expired,
            "PENDING_CANCEL" => Self::PendingCancel,
            "PENDING_NEW" => Self::PendingNew,
            _ => Self::Unknown,
        }
    }

    pub fn is_terminal(&self) -> bool {
        matches!(
            self,
            Self::Filled | Self::Canceled | Self::Rejected | Self::Expired
        )
    }
}

/// Tracked order record with idempotent `client_order_id`.
#[derive(Debug, Clone)]
pub struct TrackedOrder {
    pub client_order_id: String,
    pub symbol: String,
    pub side: SignalSide,
    pub order_kind: SignalOrderKind,
    pub orig_qty: f64,
    pub filled_qty: f64,
    pub avg_price: f64,
    pub state: OrderState,
    pub chase_attempt: u32,
}

/// Deterministic `clientOrderId` / `clientAlgoId` generator (<= 36 chars for Binance).
pub fn make_client_id(prefix: &str, symbol: &str, seq: u64, tag: &str) -> String {
    let raw = format!("{prefix}_{symbol}_{seq}_{tag}");
    if raw.len() <= 36 {
        raw
    } else {
        raw.chars().take(36).collect()
    }
}

/// Result of submitting a Post-Only entry with bounded auto-chase.
#[derive(Debug, Clone, PartialEq)]
pub struct ChaseOutcome {
    pub client_order_id: String,
    pub state: OrderState,
    pub filled_qty: f64,
    pub avg_price: f64,
    pub attempts_used: u32,
}

/// Manages active orders idempotently and enforces safe transitions.
#[derive(Debug, Default)]
pub struct OrderStateMachine {
    next_seq: u64,
    pub orders: HashMap<String, TrackedOrder>,
}

impl OrderStateMachine {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn next_order_id(&mut self, symbol: &str, tag: &str) -> String {
        self.next_seq = self.next_seq.saturating_add(1);
        make_client_id("sc", symbol, self.next_seq, tag)
    }

    pub fn next_algo_id(&mut self, symbol: &str) -> String {
        self.next_seq = self.next_seq.saturating_add(1);
        make_client_id("sl", symbol, self.next_seq, "stop")
    }

    /// Submit a single order idempotently (re-submitting an existing ID is ignored).
    pub fn submit_once<E: OrderExecutor>(
        &mut self,
        exec: &mut E,
        cmd: &PlaceOrderCmd,
    ) -> Result<TrackedOrder, ExecError> {
        if let Some(existing) = self.orders.get(&cmd.client_order_id) {
            return Ok(existing.clone());
        }
        let mut tracked = TrackedOrder {
            client_order_id: cmd.client_order_id.clone(),
            symbol: cmd.symbol.clone(),
            side: cmd.side,
            order_kind: cmd.order_kind,
            orig_qty: cmd.qty,
            filled_qty: 0.0,
            avg_price: 0.0,
            state: OrderState::PendingNew,
            chase_attempt: 0,
        };
        match exec.place_order(cmd) {
            Ok(ack) => {
                tracked.filled_qty = ack.filled_qty;
                tracked.avg_price = ack.avg_price;
                tracked.state = OrderState::from_exchange(&ack.status);
                self.orders
                    .insert(tracked.client_order_id.clone(), tracked.clone());
                Ok(tracked)
            }
            Err(ExecError::Timeout) | Err(ExecError::Disconnected) => {
                tracked.state = OrderState::Unknown;
                self.orders
                    .insert(tracked.client_order_id.clone(), tracked.clone());
                Err(ExecError::Timeout)
            }
            Err(err) => {
                tracked.state = OrderState::Rejected;
                self.orders
                    .insert(tracked.client_order_id.clone(), tracked.clone());
                Err(err)
            }
        }
    }

    /// Apply a fill / status update from User Data Stream (`ORDER_TRADE_UPDATE`).
    pub fn apply_update(
        &mut self,
        client_order_id: &str,
        status: &str,
        cumulative_filled_qty: f64,
        avg_price: f64,
    ) -> Option<TrackedOrder> {
        let entry = self.orders.get_mut(client_order_id)?;
        let next_state = OrderState::from_exchange(status);
        // Never regress a terminal order back to a non-terminal state.
        if entry.state.is_terminal() && !next_state.is_terminal() {
            return Some(entry.clone());
        }
        entry.state = next_state;
        if cumulative_filled_qty >= entry.filled_qty {
            entry.filled_qty = cumulative_filled_qty;
        }
        if avg_price > 0.0 {
            entry.avg_price = avg_price;
        }
        Some(entry.clone())
    }

    /// Submit a Post-Only (`GTX`) entry with bounded auto-chase on `-5022` rejects.
    pub fn submit_post_only_with_chase<E: OrderExecutor>(
        &mut self,
        exec: &mut E,
        symbol: &str,
        side: SignalSide,
        qty: f64,
        prices: &[f64],
        max_chase: u32,
    ) -> ChaseOutcome {
        let total_allowed = max_chase.saturating_add(1).min(prices.len() as u32).max(1);
        let mut last_id = String::new();
        let mut last_state = OrderState::Rejected;

        for attempt in 0..total_allowed {
            let price = prices
                .get(attempt as usize)
                .copied()
                .unwrap_or_else(|| prices.last().copied().unwrap_or(0.0));
            let cid = self.next_order_id(symbol, &format!("g{attempt}"));
            last_id = cid.clone();
            let cmd = PlaceOrderCmd {
                symbol: symbol.to_string(),
                client_order_id: cid,
                side,
                order_kind: SignalOrderKind::Maker,
                price: Some(price),
                qty,
                reduce_only: false,
            };
            match self.submit_once(exec, &cmd) {
                Ok(t) => {
                    if let Some(slot) = self.orders.get_mut(&t.client_order_id) {
                        slot.chase_attempt = attempt;
                    }
                    return ChaseOutcome {
                        client_order_id: t.client_order_id,
                        state: t.state,
                        filled_qty: t.filled_qty,
                        avg_price: t.avg_price,
                        attempts_used: attempt + 1,
                    };
                }
                Err(ExecError::PostOnlyRejected) => {
                    last_state = OrderState::Rejected;
                }
                Err(ExecError::Timeout) | Err(ExecError::Disconnected) => {
                    return ChaseOutcome {
                        client_order_id: last_id,
                        state: OrderState::Unknown,
                        filled_qty: 0.0,
                        avg_price: 0.0,
                        attempts_used: attempt + 1,
                    };
                }
                Err(_) => {
                    return ChaseOutcome {
                        client_order_id: last_id,
                        state: OrderState::Rejected,
                        filled_qty: 0.0,
                        avg_price: 0.0,
                        attempts_used: attempt + 1,
                    };
                }
            }
        }

        ChaseOutcome {
            client_order_id: last_id,
            state: last_state,
            filled_qty: 0.0,
            avg_price: 0.0,
            attempts_used: total_allowed,
        }
    }

    pub fn unknown_order_ids(&self) -> Vec<(String, String)> {
        self.orders
            .values()
            .filter(|o| o.state == OrderState::Unknown)
            .map(|o| (o.symbol.clone(), o.client_order_id.clone()))
            .collect()
    }
}
