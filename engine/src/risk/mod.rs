//! Pre-trade risk checks and hard safety gates.
//!
//! New entries are ALWAYS blocked when:
//! - order book is out of sync (`!book_synced`),
//! - market feed is stale (`data_age_ms > max_data_staleness_ms`),
//! - WebSocket stream is disconnected (`!ws_connected`),
//! - regime detector reports `extreme_volatility` (when configured, D-024),
//! - daily max drawdown limit is breached,
//! - consecutive-loss cooldown is active,
//! - spread exceeds `max_spread_bps`, or notional exceeds asset/global limits.

use thiserror::Error;

use crate::config::RiskConfig;

/// Runtime health snapshot evaluated before every candidate entry.
#[derive(Debug, Clone, Copy)]
pub struct PreTradeContext {
    pub book_synced: bool,
    pub ws_connected: bool,
    pub data_age_ms: u64,
    pub spread_bps: f64,
    pub is_extreme_volatility: bool,
    pub extreme_volatility_blocks_entry: bool,
    pub equity_usd: f64,
    pub day_start_equity_usd: f64,
    pub current_ts_ms: i64,
    pub open_positions_count: u32,
    pub total_open_notional_usd: f64,
    pub symbol_max_notional_usd: f64,
    pub entry_price: f64,
    pub stop_distance_price: f64,
}

/// Reason a candidate entry was rejected by pre-trade risk.
#[derive(Debug, Clone, Error, PartialEq)]
pub enum RiskReject {
    #[error("order book is not synchronized")]
    OrderBookUnsynced,
    #[error("market WebSocket connection is down")]
    Disconnected,
    #[error("market data is stale ({age_ms} ms > {max_ms} ms)")]
    StaleData { age_ms: u64, max_ms: u64 },
    #[error("blocked by extreme volatility regime (D-024)")]
    ExtremeVolatility,
    #[error("daily max drawdown reached ({dd_pct:.2}% >= {limit_pct:.2}%)")]
    DailyDrawdownLimit { dd_pct: f64, limit_pct: f64 },
    #[error("consecutive loss cooldown active until {until_ms}")]
    CooldownActive { until_ms: i64 },
    #[error("spread {spread_bps:.2} bps exceeds max {max_bps:.2} bps")]
    SpreadTooWide { spread_bps: f64, max_bps: f64 },
    #[error("max open positions reached ({open} >= {limit})")]
    MaxOpenPositions { open: u32, limit: u32 },
    #[error("invalid price or stop distance")]
    InvalidSizingInput,
    #[error("computed quantity is zero or below notional bounds")]
    ZeroQuantity,
    #[error("notional {notional:.2} exceeds total cap {limit:.2}")]
    TotalNotionalCap { notional: f64, limit: f64 },
}

/// Stateful risk manager enforcing account-level drawdown and cooldown rules.
#[derive(Debug, Clone)]
pub struct RiskManager {
    pub cfg: RiskConfig,
    pub consecutive_losses: u32,
    pub cooldown_until_ms: i64,
    pub daily_halted: bool,
}

impl RiskManager {
    pub fn new(cfg: RiskConfig) -> Self {
        Self {
            cfg,
            consecutive_losses: 0,
            cooldown_until_ms: -1,
            daily_halted: false,
        }
    }

    pub fn reset_daily(&mut self) {
        self.daily_halted = false;
    }

    /// Record a closed trade's net PnL to update consecutive-loss cooldown state.
    pub fn on_trade_closed(&mut self, net_pnl_usd: f64, close_ts_ms: i64) {
        if net_pnl_usd < 0.0 {
            self.consecutive_losses = self.consecutive_losses.saturating_add(1);
            if self.consecutive_losses >= self.cfg.cooldown.consecutive_loss_limit {
                let dur_ms = (self.cfg.cooldown.cooldown_minutes as i64) * 60_000;
                self.cooldown_until_ms = close_ts_ms.saturating_add(dur_ms);
                self.consecutive_losses = 0;
            }
        } else {
            self.consecutive_losses = 0;
        }
    }

    /// Validate all pre-trade risk gates and return allowed raw base quantity (ATR sizing).
    pub fn check_entry(&mut self, ctx: &PreTradeContext) -> Result<f64, RiskReject> {
        if !ctx.ws_connected {
            return Err(RiskReject::Disconnected);
        }
        if !ctx.book_synced {
            return Err(RiskReject::OrderBookUnsynced);
        }
        if ctx.data_age_ms > self.cfg.limits.max_data_staleness_ms {
            return Err(RiskReject::StaleData {
                age_ms: ctx.data_age_ms,
                max_ms: self.cfg.limits.max_data_staleness_ms,
            });
        }
        if ctx.extreme_volatility_blocks_entry && ctx.is_extreme_volatility {
            return Err(RiskReject::ExtremeVolatility);
        }
        if ctx.day_start_equity_usd > 0.0 {
            let dd_pct =
                ((ctx.day_start_equity_usd - ctx.equity_usd) / ctx.day_start_equity_usd) * 100.0;
            if dd_pct >= self.cfg.limits.daily_max_drawdown_pct {
                self.daily_halted = true;
            }
            if self.daily_halted {
                return Err(RiskReject::DailyDrawdownLimit {
                    dd_pct,
                    limit_pct: self.cfg.limits.daily_max_drawdown_pct,
                });
            }
        }
        if ctx.current_ts_ms < self.cooldown_until_ms {
            return Err(RiskReject::CooldownActive {
                until_ms: self.cooldown_until_ms,
            });
        }
        if !ctx.spread_bps.is_finite() || ctx.spread_bps > self.cfg.limits.max_spread_bps {
            return Err(RiskReject::SpreadTooWide {
                spread_bps: ctx.spread_bps,
                max_bps: self.cfg.limits.max_spread_bps,
            });
        }
        if ctx.open_positions_count >= self.cfg.limits.max_open_positions {
            return Err(RiskReject::MaxOpenPositions {
                open: ctx.open_positions_count,
                limit: self.cfg.limits.max_open_positions,
            });
        }
        if ctx.entry_price <= 0.0
            || ctx.stop_distance_price <= 0.0
            || !ctx.entry_price.is_finite()
            || !ctx.stop_distance_price.is_finite()
            || ctx.equity_usd <= 0.0
        {
            return Err(RiskReject::InvalidSizingInput);
        }

        // ATR risk sizing (fractional Kelly stays disabled in MVP per D-016).
        let risk_usd = ctx.equity_usd * (self.cfg.sizing.risk_per_trade_pct / 100.0);
        let qty_by_risk = risk_usd / ctx.stop_distance_price;
        let qty_by_symbol_cap = ctx.symbol_max_notional_usd / ctx.entry_price;
        let qty = qty_by_risk.min(qty_by_symbol_cap);
        if qty <= 0.0 || !qty.is_finite() {
            return Err(RiskReject::ZeroQuantity);
        }

        let notional = qty * ctx.entry_price;
        let projected_total = ctx.total_open_notional_usd + notional;
        if projected_total > self.cfg.limits.max_total_notional_usd {
            return Err(RiskReject::TotalNotionalCap {
                notional: projected_total,
                limit: self.cfg.limits.max_total_notional_usd,
            });
        }
        Ok(qty)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::AppConfig;
    use std::path::Path;

    fn load_risk() -> RiskConfig {
        let dir = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("..")
            .join("config");
        AppConfig::load_from_dir(dir)
            .map(|c| c.risk)
            .unwrap_or_else(|e| {
                // Only reached if repository config is broken during test.
                unreachable!("invalid repo config: {e}")
            })
    }

    fn base_ctx() -> PreTradeContext {
        PreTradeContext {
            book_synced: true,
            ws_connected: true,
            data_age_ms: 50,
            spread_bps: 0.5,
            is_extreme_volatility: false,
            extreme_volatility_blocks_entry: true,
            equity_usd: 10_000.0,
            day_start_equity_usd: 10_000.0,
            current_ts_ms: 1_000_000,
            open_positions_count: 0,
            total_open_notional_usd: 0.0,
            symbol_max_notional_usd: 1_000.0,
            entry_price: 50_000.0,
            stop_distance_price: 250.0,
        }
    }

    #[test]
    fn blocks_entry_on_unsynced_stale_disconnected_and_extreme_vol() {
        let mut rm = RiskManager::new(load_risk());

        let mut c = base_ctx();
        c.book_synced = false;
        assert_eq!(rm.check_entry(&c), Err(RiskReject::OrderBookUnsynced));

        let mut c = base_ctx();
        c.ws_connected = false;
        assert_eq!(rm.check_entry(&c), Err(RiskReject::Disconnected));

        let mut c = base_ctx();
        c.data_age_ms = 5_000;
        assert!(matches!(
            rm.check_entry(&c),
            Err(RiskReject::StaleData { .. })
        ));

        let mut c = base_ctx();
        c.is_extreme_volatility = true;
        assert_eq!(rm.check_entry(&c), Err(RiskReject::ExtremeVolatility));

        let mut c = base_ctx();
        c.equity_usd = 9_750.0; // -2.5% >= 2.0%
        assert!(matches!(
            rm.check_entry(&c),
            Err(RiskReject::DailyDrawdownLimit { .. })
        ));
    }

    #[test]
    fn triggers_cooldown_after_three_consecutive_losses() {
        let mut rm = RiskManager::new(load_risk());
        rm.on_trade_closed(-5.0, 1000);
        rm.on_trade_closed(-2.0, 2000);
        assert!(rm.check_entry(&base_ctx()).is_ok());
        rm.on_trade_closed(-1.0, 3000);
        let mut c = base_ctx();
        c.current_ts_ms = 4000;
        assert!(matches!(
            rm.check_entry(&c),
            Err(RiskReject::CooldownActive { .. })
        ));
    }
}
