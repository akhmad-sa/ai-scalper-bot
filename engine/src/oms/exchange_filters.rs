//! Precision rounding & validation against Binance `exchangeInfo` filters:
//! `PRICE_FILTER` (`tickSize`), `LOT_SIZE` (`stepSize`), and `MIN_NOTIONAL`.

use serde::Deserialize;
use thiserror::Error;

/// Rounding mode for tick/step quantization.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RoundMode {
    Floor,
    Ceil,
    Nearest,
}

/// Errors produced when parsing `exchangeInfo` or validating order bounds.
#[derive(Debug, Error, PartialEq)]
pub enum FilterError {
    #[error("missing required exchangeInfo filter `{0}` for symbol `{1}`")]
    MissingFilter(&'static str, String),
    #[error("invalid decimal value `{0}`")]
    InvalidDecimal(String),
    #[error("price {price} outside allowed range [{min_price}, {max_price}]")]
    PriceOutOfRange {
        price: f64,
        min_price: f64,
        max_price: f64,
    },
    #[error("quantity {qty} outside allowed range [{min_qty}, {max_qty}]")]
    QtyOutOfRange {
        qty: f64,
        min_qty: f64,
        max_qty: f64,
    },
    #[error("notional {notional} below MIN_NOTIONAL {min_notional}")]
    BelowMinNotional { notional: f64, min_notional: f64 },
}

/// Parsed Binance USD-M Futures trading rules for one symbol.
#[derive(Debug, Clone, PartialEq)]
pub struct SymbolFilters {
    pub symbol: String,
    pub min_price: f64,
    pub max_price: f64,
    pub tick_size: f64,
    pub tick_decimals: u32,
    pub min_qty: f64,
    pub max_qty: f64,
    pub step_size: f64,
    pub step_decimals: u32,
    pub min_notional: f64,
}

#[derive(Deserialize)]
struct ExchangeInfoResponse {
    symbols: Vec<ExchangeSymbol>,
}

#[derive(Deserialize)]
struct ExchangeSymbol {
    symbol: String,
    filters: Vec<serde_json::Value>,
}

fn parse_f64_field(v: &serde_json::Value, key: &str) -> Result<f64, FilterError> {
    let raw = v
        .get(key)
        .and_then(|x| x.as_str())
        .ok_or_else(|| FilterError::InvalidDecimal(key.to_string()))?;
    raw.parse::<f64>()
        .map_err(|_| FilterError::InvalidDecimal(raw.to_string()))
}

fn count_decimals(step: f64) -> u32 {
    if step <= 0.0 || !step.is_finite() {
        return 0;
    }
    let formatted = format!("{step:.12}");
    let trimmed = formatted.trim_end_matches('0');
    if let Some(pos) = trimmed.find('.') {
        trimmed.len().saturating_sub(pos + 1) as u32
    } else {
        0
    }
}

fn quantize(value: f64, step: f64, mode: RoundMode) -> f64 {
    if step <= 0.0 || !step.is_finite() || !value.is_finite() {
        return value;
    }
    let scaled = value / step;
    // Small epsilon guards exact decimal multiples represented as e.g. 9.999999999999998.
    let units = match mode {
        RoundMode::Floor => (scaled + 1e-12).floor(),
        RoundMode::Ceil => (scaled - 1e-12).ceil(),
        RoundMode::Nearest => scaled.round(),
    };
    let result = units * step;
    let dec = count_decimals(step);
    let factor = 10_f64.powi(dec as i32);
    (result * factor).round() / factor
}

impl SymbolFilters {
    /// Parse filters for `target_symbol` from a Binance `GET /fapi/v1/exchangeInfo` JSON payload.
    pub fn from_exchange_info_json(json: &str, target_symbol: &str) -> Result<Self, FilterError> {
        let info: ExchangeInfoResponse = serde_json::from_str(json)
            .map_err(|e| FilterError::InvalidDecimal(format!("exchangeInfo JSON: {e}")))?;
        let sym = info
            .symbols
            .into_iter()
            .find(|s| s.symbol.eq_ignore_ascii_case(target_symbol))
            .ok_or_else(|| FilterError::MissingFilter("SYMBOL", target_symbol.to_string()))?;

        let mut price_filter = None;
        let mut lot_size = None;
        let mut min_notional_val = None;

        for f in &sym.filters {
            match f.get("filterType").and_then(|x| x.as_str()) {
                Some("PRICE_FILTER") => price_filter = Some(f),
                Some("LOT_SIZE") => lot_size = Some(f),
                Some("MIN_NOTIONAL") => min_notional_val = Some(f),
                _ => {}
            }
        }

        let pf = price_filter
            .ok_or_else(|| FilterError::MissingFilter("PRICE_FILTER", target_symbol.to_string()))?;
        let ls = lot_size
            .ok_or_else(|| FilterError::MissingFilter("LOT_SIZE", target_symbol.to_string()))?;
        let mn = min_notional_val
            .ok_or_else(|| FilterError::MissingFilter("MIN_NOTIONAL", target_symbol.to_string()))?;

        let tick_size = parse_f64_field(pf, "tickSize")?;
        let step_size = parse_f64_field(ls, "stepSize")?;
        let min_notional = if mn.get("notional").is_some() {
            parse_f64_field(mn, "notional")?
        } else {
            parse_f64_field(mn, "minNotional")?
        };

        Ok(Self {
            symbol: sym.symbol,
            min_price: parse_f64_field(pf, "minPrice")?,
            max_price: parse_f64_field(pf, "maxPrice")?,
            tick_size,
            tick_decimals: count_decimals(tick_size),
            min_qty: parse_f64_field(ls, "minQty")?,
            max_qty: parse_f64_field(ls, "maxQty")?,
            step_size,
            step_decimals: count_decimals(step_size),
            min_notional,
        })
    }

    pub fn round_price(&self, price: f64, mode: RoundMode) -> f64 {
        quantize(price, self.tick_size, mode)
    }

    /// Always rounds quantity down to avoid exceeding risk or max notional limits.
    pub fn round_qty_floor(&self, qty: f64) -> f64 {
        quantize(qty, self.step_size, RoundMode::Floor)
    }

    /// Format price cleanly using the exact decimal places of `tickSize`.
    pub fn format_price(&self, price: f64) -> String {
        format!("{:.*}", self.tick_decimals as usize, price)
    }

    /// Format quantity cleanly using the exact decimal places of `stepSize`.
    pub fn format_qty(&self, qty: f64) -> String {
        format!("{:.*}", self.step_decimals as usize, qty)
    }

    /// Round and validate both price and quantity against all symbol filters.
    pub fn normalize_order(
        &self,
        raw_price: f64,
        raw_qty: f64,
        price_mode: RoundMode,
    ) -> Result<(f64, f64), FilterError> {
        let price = self.round_price(raw_price, price_mode);
        let qty = self.round_qty_floor(raw_qty);

        if price < self.min_price || (self.max_price > 0.0 && price > self.max_price) {
            return Err(FilterError::PriceOutOfRange {
                price,
                min_price: self.min_price,
                max_price: self.max_price,
            });
        }
        if qty < self.min_qty || (self.max_qty > 0.0 && qty > self.max_qty) {
            return Err(FilterError::QtyOutOfRange {
                qty,
                min_qty: self.min_qty,
                max_qty: self.max_qty,
            });
        }
        let notional = price * qty;
        if notional < self.min_notional {
            return Err(FilterError::BelowMinNotional {
                notional,
                min_notional: self.min_notional,
            });
        }
        Ok((price, qty))
    }
}
