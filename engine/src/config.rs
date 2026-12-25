//! Strongly-typed configuration loader and strict validator.
//!
//! Validation rules in this module must stay identical to
//! `research/src/scalper_research/config.py`. Unknown fields are rejected
//! at deserialization time to prevent silent typos in live/paper settings.

use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};

use serde::Deserialize;
use thiserror::Error;

/// Errors returned while loading or validating configuration files.
#[derive(Debug, Error)]
pub enum ConfigError {
    #[error("failed to read config file {path}: {source}")]
    Io {
        path: PathBuf,
        #[source]
        source: std::io::Error,
    },

    #[error("failed to parse YAML file {path}: {source}")]
    Yaml {
        path: PathBuf,
        #[source]
        source: serde_yaml::Error,
    },

    #[error("invalid configuration in {file}: {message}")]
    Validation { file: &'static str, message: String },
}

/// Complete validated configuration bundle loaded from `config/`.
#[derive(Debug, Clone, PartialEq)]
pub struct AppConfig {
    pub assets: AssetsConfig,
    pub strategies: StrategiesConfig,
    pub risk: RiskConfig,
    pub logging: LoggingConfig,
}

impl AppConfig {
    /// Load and validate all four YAML configuration files from `config_dir`.
    pub fn load_from_dir(config_dir: impl AsRef<Path>) -> Result<Self, ConfigError> {
        let dir = config_dir.as_ref();
        let assets: AssetsConfig = read_yaml(&dir.join("assets.yaml"))?;
        let strategies: StrategiesConfig = read_yaml(&dir.join("strategies.yaml"))?;
        let risk: RiskConfig = read_yaml(&dir.join("risk.yaml"))?;
        let logging: LoggingConfig = read_yaml(&dir.join("logging.yaml"))?;

        let cfg = Self {
            assets,
            strategies,
            risk,
            logging,
        };
        cfg.validate()?;
        Ok(cfg)
    }

    /// Validate all sections and cross-field constraints.
    pub fn validate(&self) -> Result<(), ConfigError> {
        self.assets.validate()?;
        self.strategies.validate()?;
        self.risk.validate()?;
        self.logging.validate()?;
        Ok(())
    }
}

fn read_yaml<T>(path: &Path) -> Result<T, ConfigError>
where
    T: for<'de> Deserialize<'de>,
{
    let raw = fs::read_to_string(path).map_err(|source| ConfigError::Io {
        path: path.to_path_buf(),
        source,
    })?;
    serde_yaml::from_str(&raw).map_err(|source| ConfigError::Yaml {
        path: path.to_path_buf(),
        source,
    })
}

fn validate_err(file: &'static str, message: impl Into<String>) -> ConfigError {
    ConfigError::Validation {
        file,
        message: message.into(),
    }
}

// ============================================================================
// assets.yaml
// ============================================================================

#[derive(Debug, Clone, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct AssetsConfig {
    pub account: AccountConfig,
    pub assets: Vec<AssetEntry>,
}

#[derive(Debug, Clone, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct AccountConfig {
    pub position_mode: PositionMode,
    pub margin_mode: MarginMode,
}

#[derive(Debug, Clone, Copy, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum PositionMode {
    OneWay,
    Hedge,
}

#[derive(Debug, Clone, Copy, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum MarginMode {
    Cross,
    Isolated,
}

#[derive(Debug, Clone, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct AssetEntry {
    pub symbol: String,
    pub enabled: bool,
    pub leverage: u32,
    pub max_notional_usd: f64,
    pub strategy_override: StrategyOverride,
}

#[derive(Debug, Clone, Copy, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum StrategyOverride {
    Auto,
    Trend,
    Reversal,
}

impl AssetsConfig {
    pub fn validate(&self) -> Result<(), ConfigError> {
        const FILE: &str = "assets.yaml";
        if self.assets.is_empty() {
            return Err(validate_err(
                FILE,
                "`assets` must contain at least one entry",
            ));
        }

        let mut seen = HashSet::new();
        for asset in &self.assets {
            let sym = asset.symbol.as_str();
            let valid_chars = sym
                .chars()
                .all(|c| c.is_ascii_uppercase() || c.is_ascii_digit());
            if !valid_chars || !sym.ends_with("USDT") || sym.len() <= 4 {
                return Err(validate_err(
                    FILE,
                    format!(
                        "invalid symbol `{sym}`: must be uppercase alphanumeric ending with `USDT`"
                    ),
                ));
            }
            if !seen.insert(sym) {
                return Err(validate_err(FILE, format!("duplicate symbol `{sym}`")));
            }
            if !(1..=125).contains(&asset.leverage) {
                return Err(validate_err(
                    FILE,
                    format!(
                        "`{sym}.leverage` must be in 1..=125, got {}",
                        asset.leverage
                    ),
                ));
            }
            if !asset.max_notional_usd.is_finite() || asset.max_notional_usd <= 0.0 {
                return Err(validate_err(
                    FILE,
                    format!(
                        "`{sym}.max_notional_usd` must be finite and > 0, got {}",
                        asset.max_notional_usd
                    ),
                ));
            }
        }
        Ok(())
    }
}

// ============================================================================
// strategies.yaml
// ============================================================================

#[derive(Debug, Clone, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct StrategiesConfig {
    pub data: DataConfig,
    pub fees: FeeConfig,
    pub regime: RegimeConfig,
    pub trend: TrendStrategyConfig,
    pub reversal: ReversalStrategyConfig,
}

#[derive(Debug, Clone, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct DataConfig {
    pub bar_timeframe: BarTimeframe,
    pub orderbook_depth_levels: u32,
    pub depth_update_speed_ms: u32,
    pub oi_poll_interval_sec: u32,
}

#[derive(Debug, Clone, Copy, Deserialize, PartialEq, Eq)]
pub enum BarTimeframe {
    #[serde(rename = "1s")]
    S1,
    #[serde(rename = "5s")]
    S5,
    #[serde(rename = "15s")]
    S15,
    #[serde(rename = "1m")]
    M1,
    #[serde(rename = "5m")]
    M5,
}

#[derive(Debug, Clone, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct FeeConfig {
    pub maker_bps: f64,
    pub taker_bps: f64,
    pub bnb_discount_enabled: bool,
}

#[derive(Debug, Clone, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct RegimeConfig {
    pub extreme_volatility_blocks_entry: bool,
    pub flat_on_unknown_regime: bool,
}

#[derive(Debug, Clone, Copy, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum TrendEntryOrderType {
    Ioc,
    Market,
    AggressiveLimit,
}

#[derive(Debug, Clone, Copy, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum ReversalEntryOrderType {
    PostOnly,
    Ioc,
}

#[derive(Debug, Clone, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct TrendStrategyConfig {
    pub enabled: bool,
    pub prob_threshold: f64,
    pub entry_order_type: TrendEntryOrderType,
    pub ema_periods: Vec<u32>,
    pub adx_period: u32,
    pub roc_period: u32,
    pub atr_period: u32,
    pub trailing_atr_mult: f64,
    pub max_hold_bars: u32,
}

#[derive(Debug, Clone, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct ReversalStrategyConfig {
    pub enabled: bool,
    pub prob_threshold: f64,
    pub entry_order_type: ReversalEntryOrderType,
    pub bb_period: u32,
    pub bb_stddev: f64,
    pub rsi_period: u32,
    pub stop_atr_mult: f64,
    pub post_only_max_chase: u32,
    pub post_only_chase_interval_ms: u32,
    pub max_hold_bars: u32,
}

impl StrategiesConfig {
    pub fn validate(&self) -> Result<(), ConfigError> {
        const FILE: &str = "strategies.yaml";

        if !(5..=100).contains(&self.data.orderbook_depth_levels) {
            return Err(validate_err(
                FILE,
                format!(
                    "`data.orderbook_depth_levels` must be in 5..=100, got {}",
                    self.data.orderbook_depth_levels
                ),
            ));
        }
        if !matches!(self.data.depth_update_speed_ms, 100 | 250 | 500) {
            return Err(validate_err(
                FILE,
                format!(
                    "`data.depth_update_speed_ms` must be 100, 250, or 500, got {}",
                    self.data.depth_update_speed_ms
                ),
            ));
        }
        if !(5..=300).contains(&self.data.oi_poll_interval_sec) {
            return Err(validate_err(
                FILE,
                format!(
                    "`data.oi_poll_interval_sec` must be in 5..=300, got {}",
                    self.data.oi_poll_interval_sec
                ),
            ));
        }

        if !self.fees.maker_bps.is_finite() || self.fees.maker_bps < 0.0 {
            return Err(validate_err(
                FILE,
                format!(
                    "`fees.maker_bps` must be finite and >= 0, got {}",
                    self.fees.maker_bps
                ),
            ));
        }
        if !self.fees.taker_bps.is_finite() || self.fees.taker_bps < 0.0 {
            return Err(validate_err(
                FILE,
                format!(
                    "`fees.taker_bps` must be finite and >= 0, got {}",
                    self.fees.taker_bps
                ),
            ));
        }

        // Trend validation
        if !self.trend.prob_threshold.is_finite()
            || self.trend.prob_threshold <= 0.0
            || self.trend.prob_threshold >= 1.0
        {
            return Err(validate_err(
                FILE,
                format!(
                    "`trend.prob_threshold` must be in (0, 1), got {}",
                    self.trend.prob_threshold
                ),
            ));
        }
        match self.trend.ema_periods.as_slice() {
            [fast, mid, slow] if *fast >= 1 && fast < mid && mid < slow => {}
            _ => {
                return Err(validate_err(
                    FILE,
                    format!(
                        "`trend.ema_periods` must contain exactly 3 positive strictly increasing integers, got {:?}",
                        self.trend.ema_periods
                    ),
                ));
            }
        }
        if self.trend.adx_period < 2 {
            return Err(validate_err(FILE, "`trend.adx_period` must be >= 2"));
        }
        if self.trend.roc_period < 1 {
            return Err(validate_err(FILE, "`trend.roc_period` must be >= 1"));
        }
        if self.trend.atr_period < 2 {
            return Err(validate_err(FILE, "`trend.atr_period` must be >= 2"));
        }
        if !self.trend.trailing_atr_mult.is_finite() || self.trend.trailing_atr_mult <= 0.0 {
            return Err(validate_err(
                FILE,
                "`trend.trailing_atr_mult` must be finite and > 0",
            ));
        }
        if self.trend.max_hold_bars < 1 {
            return Err(validate_err(FILE, "`trend.max_hold_bars` must be >= 1"));
        }

        // Reversal validation
        if !self.reversal.prob_threshold.is_finite()
            || self.reversal.prob_threshold <= 0.0
            || self.reversal.prob_threshold >= 1.0
        {
            return Err(validate_err(
                FILE,
                format!(
                    "`reversal.prob_threshold` must be in (0, 1), got {}",
                    self.reversal.prob_threshold
                ),
            ));
        }
        if self.reversal.bb_period < 2 {
            return Err(validate_err(FILE, "`reversal.bb_period` must be >= 2"));
        }
        if !self.reversal.bb_stddev.is_finite() || self.reversal.bb_stddev <= 0.0 {
            return Err(validate_err(
                FILE,
                "`reversal.bb_stddev` must be finite and > 0",
            ));
        }
        if self.reversal.rsi_period < 2 {
            return Err(validate_err(FILE, "`reversal.rsi_period` must be >= 2"));
        }
        if !self.reversal.stop_atr_mult.is_finite() || self.reversal.stop_atr_mult <= 0.0 {
            return Err(validate_err(
                FILE,
                "`reversal.stop_atr_mult` must be finite and > 0",
            ));
        }
        if self.reversal.post_only_max_chase > 10 {
            return Err(validate_err(
                FILE,
                format!(
                    "`reversal.post_only_max_chase` must be in 0..=10, got {}",
                    self.reversal.post_only_max_chase
                ),
            ));
        }
        if self.reversal.post_only_chase_interval_ms < 50 {
            return Err(validate_err(
                FILE,
                "`reversal.post_only_chase_interval_ms` must be >= 50",
            ));
        }
        if self.reversal.max_hold_bars < 1 {
            return Err(validate_err(FILE, "`reversal.max_hold_bars` must be >= 1"));
        }

        Ok(())
    }
}

// ============================================================================
// risk.yaml
// ============================================================================

#[derive(Debug, Clone, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct RiskConfig {
    pub sizing: SizingConfig,
    pub limits: RiskLimitsConfig,
    pub cooldown: CooldownConfig,
    pub kill_switch: KillSwitchConfig,
}

#[derive(Debug, Clone, Copy, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum SizingMethod {
    Atr,
    FractionalKelly,
}

#[derive(Debug, Clone, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct SizingConfig {
    pub method: SizingMethod,
    pub risk_per_trade_pct: f64,
    pub fractional_kelly_enabled: bool,
    pub fractional_kelly_fraction: f64,
}

#[derive(Debug, Clone, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct RiskLimitsConfig {
    pub daily_max_drawdown_pct: f64,
    pub max_open_positions: u32,
    pub max_total_notional_usd: f64,
    pub slippage_cap_bps: f64,
    pub max_spread_bps: f64,
    pub max_order_rate_per_10s: u32,
    pub max_data_staleness_ms: u64,
}

#[derive(Debug, Clone, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct CooldownConfig {
    pub consecutive_loss_limit: u32,
    pub cooldown_minutes: u32,
}

#[derive(Debug, Clone, Copy, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum EmergencyCloseOrderType {
    Market,
    Ioc,
}

#[derive(Debug, Clone, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct KillSwitchConfig {
    pub require_exchange_stop: bool,
    pub emergency_close_order_type: EmergencyCloseOrderType,
}

impl RiskConfig {
    pub fn validate(&self) -> Result<(), ConfigError> {
        const FILE: &str = "risk.yaml";

        if !self.sizing.risk_per_trade_pct.is_finite()
            || self.sizing.risk_per_trade_pct <= 0.0
            || self.sizing.risk_per_trade_pct > 5.0
        {
            return Err(validate_err(
                FILE,
                format!(
                    "`sizing.risk_per_trade_pct` must be in (0, 5.0], got {}",
                    self.sizing.risk_per_trade_pct
                ),
            ));
        }
        if !self.sizing.fractional_kelly_fraction.is_finite()
            || self.sizing.fractional_kelly_fraction <= 0.0
            || self.sizing.fractional_kelly_fraction > 0.5
        {
            return Err(validate_err(
                FILE,
                format!(
                    "`sizing.fractional_kelly_fraction` must be in (0, 0.5], got {}",
                    self.sizing.fractional_kelly_fraction
                ),
            ));
        }
        if self.sizing.method == SizingMethod::FractionalKelly
            && !self.sizing.fractional_kelly_enabled
        {
            return Err(validate_err(
                FILE,
                "`sizing.method` cannot be `fractional_kelly` while `fractional_kelly_enabled` is false",
            ));
        }

        if !self.limits.daily_max_drawdown_pct.is_finite()
            || self.limits.daily_max_drawdown_pct <= 0.0
            || self.limits.daily_max_drawdown_pct > 20.0
        {
            return Err(validate_err(
                FILE,
                format!(
                    "`limits.daily_max_drawdown_pct` must be in (0, 20.0], got {}",
                    self.limits.daily_max_drawdown_pct
                ),
            ));
        }
        if self.limits.max_open_positions < 1 {
            return Err(validate_err(
                FILE,
                "`limits.max_open_positions` must be >= 1",
            ));
        }
        if !self.limits.max_total_notional_usd.is_finite()
            || self.limits.max_total_notional_usd <= 0.0
        {
            return Err(validate_err(
                FILE,
                "`limits.max_total_notional_usd` must be finite and > 0",
            ));
        }
        if !self.limits.slippage_cap_bps.is_finite() || self.limits.slippage_cap_bps <= 0.0 {
            return Err(validate_err(
                FILE,
                "`limits.slippage_cap_bps` must be finite and > 0",
            ));
        }
        if !self.limits.max_spread_bps.is_finite() || self.limits.max_spread_bps <= 0.0 {
            return Err(validate_err(
                FILE,
                "`limits.max_spread_bps` must be finite and > 0",
            ));
        }
        if !(1..=300).contains(&self.limits.max_order_rate_per_10s) {
            return Err(validate_err(
                FILE,
                format!(
                    "`limits.max_order_rate_per_10s` must be in 1..=300 (Binance limit), got {}",
                    self.limits.max_order_rate_per_10s
                ),
            ));
        }
        if self.limits.max_data_staleness_ms < 1 {
            return Err(validate_err(
                FILE,
                "`limits.max_data_staleness_ms` must be >= 1",
            ));
        }

        if self.cooldown.consecutive_loss_limit < 1 {
            return Err(validate_err(
                FILE,
                "`cooldown.consecutive_loss_limit` must be >= 1",
            ));
        }
        if self.cooldown.cooldown_minutes < 1 {
            return Err(validate_err(
                FILE,
                "`cooldown.cooldown_minutes` must be >= 1",
            ));
        }

        Ok(())
    }
}

// ============================================================================
// logging.yaml
// ============================================================================

#[derive(Debug, Clone, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct LoggingConfig {
    pub level: LogLevel,
    pub format: LogFormat,
    pub output_dir: String,
    pub rotation: LogRotation,
    pub max_file_size_mb: u32,
    pub retention_days: u32,
    pub async_buffer_size: usize,
}

#[derive(Debug, Clone, Copy, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "UPPERCASE")]
pub enum LogLevel {
    Trace,
    Debug,
    Info,
    Warn,
    Error,
}

#[derive(Debug, Clone, Copy, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum LogFormat {
    Json,
    Text,
}

#[derive(Debug, Clone, Copy, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum LogRotation {
    Hourly,
    Daily,
    Never,
}

impl LoggingConfig {
    pub fn validate(&self) -> Result<(), ConfigError> {
        const FILE: &str = "logging.yaml";

        if self.output_dir.trim().is_empty() {
            return Err(validate_err(FILE, "`output_dir` must not be empty"));
        }
        if self.max_file_size_mb < 1 {
            return Err(validate_err(FILE, "`max_file_size_mb` must be >= 1"));
        }
        if self.retention_days < 1 {
            return Err(validate_err(FILE, "`retention_days` must be >= 1"));
        }
        if self.async_buffer_size < 64 {
            return Err(validate_err(FILE, "`async_buffer_size` must be >= 64"));
        }
        Ok(())
    }
}

// ============================================================================
// Tests
// ============================================================================

#[cfg(test)]
#[allow(clippy::unwrap_used, clippy::expect_used)]
mod tests {
    use super::*;

    fn repo_config_dir() -> PathBuf {
        Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("..")
            .join("config")
    }

    fn load_valid() -> AppConfig {
        AppConfig::load_from_dir(repo_config_dir()).expect("repository config/*.yaml must be valid")
    }

    #[test]
    fn repository_configs_are_valid() {
        let cfg = load_valid();
        assert_eq!(cfg.assets.account.position_mode, PositionMode::OneWay);
        assert_eq!(cfg.assets.account.margin_mode, MarginMode::Cross);
        assert_eq!(cfg.strategies.data.bar_timeframe, BarTimeframe::M1);
        assert!(!cfg.risk.sizing.fractional_kelly_enabled);
        assert!(cfg
            .assets
            .assets
            .iter()
            .any(|a| a.symbol == "BTCUSDT" && a.enabled));
        // ETHUSDT may be toggled on/off in config/assets.yaml by the operator (D-004).
        assert!(cfg.assets.assets.iter().any(|a| a.symbol == "ETHUSDT"));
        assert!(cfg.assets.assets.iter().any(|a| a.enabled));
        assert!(cfg
            .assets
            .assets
            .iter()
            .any(|a| a.symbol == "SOLUSDT" && !a.enabled));
    }

    #[test]
    fn rejects_unknown_field() {
        let yaml = r#"
level: "INFO"
format: "json"
output_dir: "data/logs"
rotation: "daily"
max_file_size_mb: 100
retention_days: 14
async_buffer_size: 4096
unexpected_key: true
"#;
        let res: Result<LoggingConfig, _> = serde_yaml::from_str(yaml);
        assert!(res.is_err());
    }

    #[test]
    fn rejects_duplicate_and_invalid_symbols() {
        let mut cfg = load_valid();
        cfg.assets.assets[1].symbol = "BTCUSDT".to_string();
        assert!(cfg.validate().is_err());

        let mut cfg = load_valid();
        cfg.assets.assets[0].symbol = "btcusdt".to_string();
        assert!(cfg.validate().is_err());

        let mut cfg = load_valid();
        cfg.assets.assets[0].symbol = "BTCUSD".to_string();
        assert!(cfg.validate().is_err());
    }

    #[test]
    fn rejects_invalid_leverage_and_notional() {
        let mut cfg = load_valid();
        cfg.assets.assets[0].leverage = 126;
        assert!(cfg.validate().is_err());

        let mut cfg = load_valid();
        cfg.assets.assets[0].leverage = 0;
        assert!(cfg.validate().is_err());

        let mut cfg = load_valid();
        cfg.assets.assets[0].max_notional_usd = -10.0;
        assert!(cfg.validate().is_err());
    }

    #[test]
    fn rejects_invalid_strategy_params() {
        let mut cfg = load_valid();
        cfg.strategies.data.depth_update_speed_ms = 50;
        assert!(cfg.validate().is_err());

        let mut cfg = load_valid();
        cfg.strategies.trend.ema_periods = vec![21, 9, 50];
        assert!(cfg.validate().is_err());

        let mut cfg = load_valid();
        cfg.strategies.trend.prob_threshold = 1.0;
        assert!(cfg.validate().is_err());

        let mut cfg = load_valid();
        cfg.strategies.fees.taker_bps = -1.0;
        assert!(cfg.validate().is_err());
    }

    #[test]
    fn rejects_kelly_when_disabled_and_excess_order_rate() {
        let mut cfg = load_valid();
        cfg.risk.sizing.method = SizingMethod::FractionalKelly;
        cfg.risk.sizing.fractional_kelly_enabled = false;
        assert!(cfg.validate().is_err());

        let mut cfg = load_valid();
        cfg.risk.limits.max_order_rate_per_10s = 301;
        assert!(cfg.validate().is_err());

        let mut cfg = load_valid();
        cfg.risk.limits.daily_max_drawdown_pct = 25.0;
        assert!(cfg.validate().is_err());
    }

    #[test]
    fn rejects_invalid_logging_params() {
        let mut cfg = load_valid();
        cfg.logging.output_dir = "   ".to_string();
        assert!(cfg.validate().is_err());

        let mut cfg = load_valid();
        cfg.logging.async_buffer_size = 16;
        assert!(cfg.validate().is_err());
    }
}
