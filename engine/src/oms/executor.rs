//! Abstraction over exchange execution enabling deterministic chaos testing.

use thiserror::Error;

use crate::features::{SignalOrderKind, SignalSide};

#[derive(Debug, Clone, Error, PartialEq)]
pub enum ExecError {
    #[error("post-only order would cross book (-5022)")]
    PostOnlyRejected,
    #[error("exchange rejected order ({code}): {message}")]
    Rejected { code: i64, message: String },
    #[error("request timed out — order status unknown")]
    Timeout,
    #[error("connection lost during request — order status unknown")]
    Disconnected,
    #[error("internal rate limit exceeded")]
    RateLimited,
}

#[derive(Debug, Clone, PartialEq)]
pub struct ExchangePosition {
    pub symbol: String,
    /// Signed quantity (> 0 long, < 0 short, 0 flat).
    pub qty: f64,
    pub entry_price: f64,
    pub position_side: String,
}

#[derive(Debug, Clone, PartialEq)]
pub struct ExchangeOpenOrder {
    pub symbol: String,
    pub client_order_id: String,
    pub side: SignalSide,
    pub price: f64,
    pub orig_qty: f64,
    pub filled_qty: f64,
    pub status: String,
}

#[derive(Debug, Clone, PartialEq)]
pub struct ExchangeAlgoOrder {
    pub symbol: String,
    pub client_algo_id: String,
    pub side: SignalSide,
    pub trigger_price: f64,
    pub quantity: f64,
    pub reduce_only: bool,
    pub status: String,
}

#[derive(Debug, Clone)]
pub struct PlaceOrderCmd {
    pub symbol: String,
    pub client_order_id: String,
    pub side: SignalSide,
    pub order_kind: SignalOrderKind,
    pub price: Option<f64>,
    pub qty: f64,
    pub reduce_only: bool,
}

#[derive(Debug, Clone)]
pub struct PlaceAlgoStopCmd {
    pub symbol: String,
    pub client_algo_id: String,
    pub side: SignalSide,
    pub trigger_price: f64,
    pub qty: f64,
    pub reduce_only: bool,
}

#[derive(Debug, Clone, PartialEq)]
pub struct OrderAck {
    pub client_order_id: String,
    pub filled_qty: f64,
    pub avg_price: f64,
    pub status: String,
}

/// Execution interface implemented by Binance `ws-fapi` client and chaos-test mocks.
pub trait OrderExecutor {
    fn place_order(&mut self, cmd: &PlaceOrderCmd) -> Result<OrderAck, ExecError>;
    fn cancel_order(&mut self, symbol: &str, client_order_id: &str) -> Result<(), ExecError>;
    fn query_order(
        &self,
        symbol: &str,
        client_order_id: &str,
    ) -> Result<Option<OrderAck>, ExecError>;
    fn place_algo_stop(&mut self, cmd: &PlaceAlgoStopCmd) -> Result<String, ExecError>;
    fn cancel_algo_stop(&mut self, symbol: &str, client_algo_id: &str) -> Result<(), ExecError>;
    fn fetch_positions(&self) -> Result<Vec<ExchangePosition>, ExecError>;
    fn fetch_open_orders(&self) -> Result<Vec<ExchangeOpenOrder>, ExecError>;
    fn fetch_open_algo_orders(&self) -> Result<Vec<ExchangeAlgoOrder>, ExecError>;
}
