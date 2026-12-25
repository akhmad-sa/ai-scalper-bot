//! Strictly causal incremental feature engine matching `docs/FEATURE_SPEC.md` (v1.0)
//! and `research/src/scalper_research/backtest/features.py` bit-for-bit in IEEE-754 `f64`.

use std::collections::VecDeque;

use serde::{Deserialize, Serialize};

use crate::config::StrategiesConfig;

pub const EPS: f64 = 1e-12;
pub const MS_PER_DAY: i64 = 86_400_000;

/// Ordered list of all 32 features/flags in `FEATURE_SPEC.md` v1.0.
pub const FEATURE_NAMES: [&str; 32] = [
    "ema_fast",
    "ema_mid",
    "ema_slow",
    "ema_spread_norm",
    "vwap",
    "vwap_slope",
    "adx",
    "roc",
    "vol_spike_ratio",
    "obi",
    "cvd",
    "cvd_slope",
    "oi_pct_change",
    "bb_upper",
    "bb_lower",
    "bb_pct_b",
    "bb_dist_sigma",
    "price_zscore",
    "rsi",
    "rsi_div_signal",
    "cvd_div_signal",
    "wick_upper_ratio",
    "wick_lower_ratio",
    "exhaustion_wick_score",
    "absorption_score",
    "funding_rate",
    "funding_zscore",
    "atr",
    "atr_bps",
    "is_l2_proxy",
    "is_oi_proxy",
    "warmup_complete",
];

/// Ordered 20-feature subset consumed by the exported P4 ONNX models.
pub const MODEL_FEATURE_NAMES: [&str; 20] = [
    "ema_spread_norm",
    "vwap_slope",
    "adx",
    "roc",
    "vol_spike_ratio",
    "obi",
    "cvd_slope",
    "oi_pct_change",
    "bb_pct_b",
    "price_zscore",
    "rsi",
    "rsi_div_signal",
    "cvd_div_signal",
    "wick_upper_ratio",
    "wick_lower_ratio",
    "exhaustion_wick_score",
    "absorption_score",
    "funding_rate",
    "funding_zscore",
    "atr_bps",
];

/// Single closed bar fed into the incremental feature engine.
#[derive(Debug, Clone, Copy, Default, Deserialize, Serialize)]
pub struct BarInput {
    pub exchange_ts_ms: i64,
    pub close_ts_ms: i64,
    pub open: f64,
    pub high: f64,
    pub low: f64,
    pub close: f64,
    pub volume: f64,
    pub taker_buy_volume: f64,
    pub l2_bid_qty_sum: Option<f64>,
    pub l2_ask_qty_sum: Option<f64>,
    pub open_interest: Option<f64>,
    pub funding_rate_event: Option<f64>,
}

/// Zero-allocation output struct holding all 32 causal features in `f64`.
#[derive(Debug, Clone, Copy, Default, PartialEq, Serialize, Deserialize)]
pub struct FeatureVector {
    pub ema_fast: f64,
    pub ema_mid: f64,
    pub ema_slow: f64,
    pub ema_spread_norm: f64,
    pub vwap: f64,
    pub vwap_slope: f64,
    pub adx: f64,
    pub roc: f64,
    pub vol_spike_ratio: f64,
    pub obi: f64,
    pub cvd: f64,
    pub cvd_slope: f64,
    pub oi_pct_change: f64,
    pub bb_upper: f64,
    pub bb_lower: f64,
    pub bb_pct_b: f64,
    pub bb_dist_sigma: f64,
    pub price_zscore: f64,
    pub rsi: f64,
    pub rsi_div_signal: f64,
    pub cvd_div_signal: f64,
    pub wick_upper_ratio: f64,
    pub wick_lower_ratio: f64,
    pub exhaustion_wick_score: f64,
    pub absorption_score: f64,
    pub funding_rate: f64,
    pub funding_zscore: f64,
    pub atr: f64,
    pub atr_bps: f64,
    pub is_l2_proxy: f64,
    pub is_oi_proxy: f64,
    pub warmup_complete: f64,
}

impl FeatureVector {
    /// Fill the pre-allocated `[f32; 20]` ONNX input slice without heap allocation.
    pub fn write_model_input_f32(&self, out: &mut [f32; 20]) {
        out[0] = self.ema_spread_norm as f32;
        out[1] = self.vwap_slope as f32;
        out[2] = self.adx as f32;
        out[3] = self.roc as f32;
        out[4] = self.vol_spike_ratio as f32;
        out[5] = self.obi as f32;
        out[6] = self.cvd_slope as f32;
        out[7] = self.oi_pct_change as f32;
        out[8] = self.bb_pct_b as f32;
        out[9] = self.price_zscore as f32;
        out[10] = self.rsi as f32;
        out[11] = self.rsi_div_signal as f32;
        out[12] = self.cvd_div_signal as f32;
        out[13] = self.wick_upper_ratio as f32;
        out[14] = self.wick_lower_ratio as f32;
        out[15] = self.exhaustion_wick_score as f32;
        out[16] = self.absorption_score as f32;
        out[17] = self.funding_rate as f32;
        out[18] = self.funding_zscore as f32;
        out[19] = self.atr_bps as f32;
    }

    /// Return the value of a named feature (used in tests and debugging).
    pub fn get_by_name(&self, name: &str) -> Option<f64> {
        match name {
            "ema_fast" => Some(self.ema_fast),
            "ema_mid" => Some(self.ema_mid),
            "ema_slow" => Some(self.ema_slow),
            "ema_spread_norm" => Some(self.ema_spread_norm),
            "vwap" => Some(self.vwap),
            "vwap_slope" => Some(self.vwap_slope),
            "adx" => Some(self.adx),
            "roc" => Some(self.roc),
            "vol_spike_ratio" => Some(self.vol_spike_ratio),
            "obi" => Some(self.obi),
            "cvd" => Some(self.cvd),
            "cvd_slope" => Some(self.cvd_slope),
            "oi_pct_change" => Some(self.oi_pct_change),
            "bb_upper" => Some(self.bb_upper),
            "bb_lower" => Some(self.bb_lower),
            "bb_pct_b" => Some(self.bb_pct_b),
            "bb_dist_sigma" => Some(self.bb_dist_sigma),
            "price_zscore" => Some(self.price_zscore),
            "rsi" => Some(self.rsi),
            "rsi_div_signal" => Some(self.rsi_div_signal),
            "cvd_div_signal" => Some(self.cvd_div_signal),
            "wick_upper_ratio" => Some(self.wick_upper_ratio),
            "wick_lower_ratio" => Some(self.wick_lower_ratio),
            "exhaustion_wick_score" => Some(self.exhaustion_wick_score),
            "absorption_score" => Some(self.absorption_score),
            "funding_rate" => Some(self.funding_rate),
            "funding_zscore" => Some(self.funding_zscore),
            "atr" => Some(self.atr),
            "atr_bps" => Some(self.atr_bps),
            "is_l2_proxy" => Some(self.is_l2_proxy),
            "is_oi_proxy" => Some(self.is_oi_proxy),
            "warmup_complete" => Some(self.warmup_complete),
            _ => None,
        }
    }
}

#[derive(Debug, Clone)]
struct Ema {
    alpha: f64,
    value: Option<f64>,
}

impl Ema {
    fn new(period: usize) -> Self {
        Self {
            alpha: 2.0 / (period as f64 + 1.0),
            value: None,
        }
    }

    fn update(&mut self, x: f64) -> f64 {
        let next = match self.value {
            None => x,
            Some(prev) => self.alpha * x + (1.0 - self.alpha) * prev,
        };
        self.value = Some(next);
        next
    }
}

#[derive(Debug, Clone)]
struct WilderAtr {
    period: usize,
    prev_close: Option<f64>,
    value: Option<f64>,
    seed_sum: f64,
    count: usize,
}

impl WilderAtr {
    fn new(period: usize) -> Self {
        Self {
            period,
            prev_close: None,
            value: None,
            seed_sum: 0.0,
            count: 0,
        }
    }

    fn update(&mut self, high: f64, low: f64, close: f64) -> f64 {
        let tr = match self.prev_close {
            None => high - low,
            Some(pc) => (high - low).max((high - pc).abs()).max((low - pc).abs()),
        };
        self.prev_close = Some(close);
        self.count += 1;

        if self.count < self.period {
            self.seed_sum += tr;
            return self.seed_sum / (self.count as f64);
        }
        if self.count == self.period {
            self.seed_sum += tr;
            let v = self.seed_sum / (self.period as f64);
            self.value = Some(v);
            return v;
        }
        let prev = self.value.unwrap_or(tr);
        let p = self.period as f64;
        let next = (prev * (p - 1.0) + tr) / p;
        self.value = Some(next);
        next
    }
}

#[derive(Debug, Clone)]
struct WilderRsi {
    period: usize,
    prev_close: Option<f64>,
    avg_gain: Option<f64>,
    avg_loss: Option<f64>,
    gain_sum: f64,
    loss_sum: f64,
    count: usize,
}

impl WilderRsi {
    fn new(period: usize) -> Self {
        Self {
            period,
            prev_close: None,
            avg_gain: None,
            avg_loss: None,
            gain_sum: 0.0,
            loss_sum: 0.0,
            count: 0,
        }
    }

    fn update(&mut self, close: f64) -> f64 {
        let Some(pc) = self.prev_close else {
            self.prev_close = Some(close);
            return 50.0;
        };
        let diff = close - pc;
        self.prev_close = Some(close);
        let gain = if diff > 0.0 { diff } else { 0.0 };
        let loss = if diff < 0.0 { -diff } else { 0.0 };
        self.count += 1;

        if self.count < self.period {
            self.gain_sum += gain;
            self.loss_sum += loss;
            return 50.0;
        }
        let p = self.period as f64;
        if self.count == self.period {
            self.gain_sum += gain;
            self.loss_sum += loss;
            self.avg_gain = Some(self.gain_sum / p);
            self.avg_loss = Some(self.loss_sum / p);
        } else {
            let pg = self.avg_gain.unwrap_or(0.0);
            let pl = self.avg_loss.unwrap_or(0.0);
            self.avg_gain = Some((pg * (p - 1.0) + gain) / p);
            self.avg_loss = Some((pl * (p - 1.0) + loss) / p);
        }
        let ag = self.avg_gain.unwrap_or(0.0);
        let al = self.avg_loss.unwrap_or(0.0);
        if ag == 0.0 && al == 0.0 {
            return 50.0;
        }
        if al == 0.0 {
            return 100.0;
        }
        let rs = ag / al;
        100.0 - (100.0 / (1.0 + rs))
    }
}

#[derive(Debug, Clone)]
struct WilderAdx {
    period: usize,
    prev_high: Option<f64>,
    prev_low: Option<f64>,
    prev_close: Option<f64>,
    tr_smooth: Option<f64>,
    plus_dm_smooth: Option<f64>,
    minus_dm_smooth: Option<f64>,
    dx_seed: Vec<f64>,
    tr_seed: f64,
    plus_seed: f64,
    minus_seed: f64,
    count: usize,
    value: f64,
}

impl WilderAdx {
    fn new(period: usize) -> Self {
        Self {
            period,
            prev_high: None,
            prev_low: None,
            prev_close: None,
            tr_smooth: None,
            plus_dm_smooth: None,
            minus_dm_smooth: None,
            dx_seed: Vec::with_capacity(period),
            tr_seed: 0.0,
            plus_seed: 0.0,
            minus_seed: 0.0,
            count: 0,
            value: 0.0,
        }
    }

    fn update(&mut self, high: f64, low: f64, close: f64) -> f64 {
        let (Some(ph), Some(pl), Some(pc)) = (self.prev_high, self.prev_low, self.prev_close)
        else {
            self.prev_high = Some(high);
            self.prev_low = Some(low);
            self.prev_close = Some(close);
            return 0.0;
        };
        let up_move = high - ph;
        let down_move = pl - low;
        let plus_dm = if up_move > down_move && up_move > 0.0 {
            up_move
        } else {
            0.0
        };
        let minus_dm = if down_move > up_move && down_move > 0.0 {
            down_move
        } else {
            0.0
        };
        let tr = (high - low).max((high - pc).abs()).max((low - pc).abs());
        self.prev_high = Some(high);
        self.prev_low = Some(low);
        self.prev_close = Some(close);
        self.count += 1;

        if self.count < self.period {
            self.tr_seed += tr;
            self.plus_seed += plus_dm;
            self.minus_seed += minus_dm;
            return 0.0;
        }
        let p = self.period as f64;
        if self.count == self.period {
            self.tr_smooth = Some(self.tr_seed + tr);
            self.plus_dm_smooth = Some(self.plus_seed + plus_dm);
            self.minus_dm_smooth = Some(self.minus_seed + minus_dm);
        } else {
            let tr_prev = self.tr_smooth.unwrap_or(0.0);
            let p_prev = self.plus_dm_smooth.unwrap_or(0.0);
            let m_prev = self.minus_dm_smooth.unwrap_or(0.0);
            self.tr_smooth = Some(tr_prev - (tr_prev / p) + tr);
            self.plus_dm_smooth = Some(p_prev - (p_prev / p) + plus_dm);
            self.minus_dm_smooth = Some(m_prev - (m_prev / p) + minus_dm);
        }
        let tr_s = self.tr_smooth.unwrap_or(0.0);
        let p_s = self.plus_dm_smooth.unwrap_or(0.0);
        let m_s = self.minus_dm_smooth.unwrap_or(0.0);
        let dx = if tr_s <= EPS {
            0.0
        } else {
            let plus_di = 100.0 * p_s / tr_s;
            let minus_di = 100.0 * m_s / tr_s;
            let denom = plus_di + minus_di;
            if denom <= EPS {
                0.0
            } else {
                100.0 * (plus_di - minus_di).abs() / denom
            }
        };

        if self.value == 0.0 && self.dx_seed.len() < self.period {
            self.dx_seed.push(dx);
            if self.dx_seed.len() == self.period {
                self.value = self.dx_seed.iter().sum::<f64>() / p;
            }
            return self.value;
        }
        self.value = (self.value * (p - 1.0) + dx) / p;
        self.value
    }
}

fn push_bounded(deque: &mut VecDeque<f64>, val: f64, max_len: usize) {
    if deque.len() >= max_len {
        deque.pop_front();
    }
    deque.push_back(val);
}

/// Incremental Trend & Reversal feature engine matching Python 1:1.
#[derive(Debug, Clone)]
pub struct FeatureEngine {
    ema_fast: Ema,
    ema_mid: Ema,
    ema_slow: Ema,
    adx_ind: WilderAdx,
    atr_ind: WilderAtr,
    rsi_ind: WilderRsi,
    roc_period: usize,
    bb_period: usize,
    bb_stddev: f64,
    slope_lookback: usize,
    vol_lookback: usize,
    div_lookback: usize,
    oi_lookback: usize,
    funding_window: usize,
    warmup_bars: usize,
    bar_count: usize,
    active_day: Option<i64>,
    cum_pv: f64,
    cum_vol: f64,
    cvd: f64,
    closes: VecDeque<f64>,
    closes_cap: usize,
    volumes_prev: VecDeque<f64>,
    vwap_hist: VecDeque<f64>,
    cvd_hist: VecDeque<f64>,
    cvd_hist_cap: usize,
    rsi_hist: VecDeque<f64>,
    oi_hist: VecDeque<f64>,
    last_funding_rate: f64,
    funding_hist: VecDeque<f64>,
}

impl FeatureEngine {
    /// Build a feature engine directly from validated `config/strategies.yaml`.
    pub fn from_strategies_config(cfg: &StrategiesConfig) -> Self {
        let fast = cfg.trend.ema_periods.first().copied().unwrap_or(9) as usize;
        let mid = cfg.trend.ema_periods.get(1).copied().unwrap_or(21) as usize;
        let slow = cfg.trend.ema_periods.get(2).copied().unwrap_or(50) as usize;
        Self::new(
            (fast, mid, slow),
            cfg.trend.adx_period as usize,
            cfg.trend.roc_period as usize,
            cfg.trend.atr_period as usize,
            cfg.reversal.bb_period as usize,
            cfg.reversal.bb_stddev,
            cfg.reversal.rsi_period as usize,
        )
    }

    pub fn new(
        ema_periods: (usize, usize, usize),
        adx_period: usize,
        roc_period: usize,
        atr_period: usize,
        bb_period: usize,
        bb_stddev: f64,
        rsi_period: usize,
    ) -> Self {
        let slope_lookback = 5;
        let vol_lookback = 20;
        let div_lookback = 10;
        let oi_lookback = 5;
        let funding_window = 30;
        let closes_cap = roc_period.max(bb_period).max(div_lookback) + 1;
        let cvd_hist_cap = slope_lookback.max(div_lookback) + 1;
        let warmup_bars = ema_periods
            .2
            .max(adx_period * 2)
            .max(bb_period)
            .max(atr_period * 2)
            .max(21);

        Self {
            ema_fast: Ema::new(ema_periods.0),
            ema_mid: Ema::new(ema_periods.1),
            ema_slow: Ema::new(ema_periods.2),
            adx_ind: WilderAdx::new(adx_period),
            atr_ind: WilderAtr::new(atr_period),
            rsi_ind: WilderRsi::new(rsi_period),
            roc_period,
            bb_period,
            bb_stddev,
            slope_lookback,
            vol_lookback,
            div_lookback,
            oi_lookback,
            funding_window,
            warmup_bars,
            bar_count: 0,
            active_day: None,
            cum_pv: 0.0,
            cum_vol: 0.0,
            cvd: 0.0,
            closes: VecDeque::with_capacity(closes_cap),
            closes_cap,
            volumes_prev: VecDeque::with_capacity(vol_lookback),
            vwap_hist: VecDeque::with_capacity(slope_lookback + 1),
            cvd_hist: VecDeque::with_capacity(cvd_hist_cap),
            cvd_hist_cap,
            rsi_hist: VecDeque::with_capacity(div_lookback + 1),
            oi_hist: VecDeque::with_capacity(oi_lookback + 1),
            last_funding_rate: 0.0,
            funding_hist: VecDeque::with_capacity(funding_window),
        }
    }

    fn compute_divergence(&self, close: f64, osc_val: f64, osc_hist: &VecDeque<f64>) -> f64 {
        let needed = self.div_lookback + 1;
        if self.closes.len() < needed || osc_hist.len() < needed {
            return 0.0;
        }
        let c_start = self.closes.len() - needed;
        let o_start = osc_hist.len() - needed;

        let mut min_c = f64::INFINITY;
        let mut min_i = 0usize;
        let mut max_c = f64::NEG_INFINITY;
        let mut max_i = 0usize;
        for i in 0..self.div_lookback {
            let cv = self.closes.get(c_start + i).copied().unwrap_or(0.0);
            if cv < min_c {
                min_c = cv;
                min_i = i;
            }
            if cv > max_c {
                max_c = cv;
                max_i = i;
            }
        }
        let osc_at_min = osc_hist.get(o_start + min_i).copied().unwrap_or(0.0);
        let osc_at_max = osc_hist.get(o_start + max_i).copied().unwrap_or(0.0);

        if close < min_c && osc_val > osc_at_min {
            return 1.0;
        }
        if close > max_c && osc_val < osc_at_max {
            return -1.0;
        }
        0.0
    }

    /// Advance state by one closed bar and return the causal feature vector.
    pub fn update(&mut self, bar: &BarInput) -> FeatureVector {
        self.bar_count += 1;
        let utc_day = bar.exchange_ts_ms.div_euclid(MS_PER_DAY);
        if self.active_day != Some(utc_day) {
            self.active_day = Some(utc_day);
            self.cum_pv = 0.0;
            self.cum_vol = 0.0;
            self.cvd = 0.0;
            self.vwap_hist.clear();
            self.cvd_hist.clear();
        }

        if let Some(fr) = bar.funding_rate_event {
            self.last_funding_rate = fr;
            push_bounded(&mut self.funding_hist, fr, self.funding_window);
        }

        let mean_vol_prev = if self.volumes_prev.is_empty() {
            0.0
        } else {
            self.volumes_prev.iter().sum::<f64>() / (self.volumes_prev.len() as f64)
        };
        let vol_spike_ratio = if mean_vol_prev > EPS {
            bar.volume / mean_vol_prev
        } else {
            1.0
        };

        let ema_f = self.ema_fast.update(bar.close);
        let ema_m = self.ema_mid.update(bar.close);
        let ema_s = self.ema_slow.update(bar.close);
        let ema_spread_norm = (ema_f - ema_s) / bar.close.max(EPS);

        let typical_price = (bar.high + bar.low + bar.close) / 3.0;
        self.cum_pv += typical_price * bar.volume;
        self.cum_vol += bar.volume;
        let vwap = if self.cum_vol > EPS {
            self.cum_pv / self.cum_vol
        } else {
            bar.close
        };
        push_bounded(&mut self.vwap_hist, vwap, self.slope_lookback + 1);
        let vwap_slope = if self.vwap_hist.len() > self.slope_lookback {
            let first = self.vwap_hist.front().copied().unwrap_or(vwap);
            (vwap - first) / bar.close.max(EPS)
        } else {
            0.0
        };

        let adx = self.adx_ind.update(bar.high, bar.low, bar.close);
        let atr = self.atr_ind.update(bar.high, bar.low, bar.close);
        let atr_bps = (atr / bar.close.max(EPS)) * 10_000.0;
        let rsi = self.rsi_ind.update(bar.close);

        push_bounded(&mut self.closes, bar.close, self.closes_cap);
        push_bounded(&mut self.rsi_hist, rsi, self.div_lookback + 1);

        let roc = if self.closes.len() > self.roc_period {
            let idx = self.closes.len() - self.roc_period - 1;
            let prev = self.closes.get(idx).copied().unwrap_or(bar.close);
            (bar.close - prev) / prev.max(EPS)
        } else {
            0.0
        };

        let taker_sell = (bar.volume - bar.taker_buy_volume).max(0.0);
        let delta = bar.taker_buy_volume - taker_sell;
        self.cvd += delta;
        push_bounded(&mut self.cvd_hist, self.cvd, self.cvd_hist_cap);
        let cvd_slope = if self.cvd_hist.len() > self.slope_lookback && mean_vol_prev > EPS {
            let idx = self.cvd_hist.len() - self.slope_lookback - 1;
            let prev = self.cvd_hist.get(idx).copied().unwrap_or(self.cvd);
            (self.cvd - prev) / (mean_vol_prev * (self.slope_lookback as f64))
        } else {
            0.0
        };

        let (obi, wall_denom, is_l2_proxy) = match (bar.l2_bid_qty_sum, bar.l2_ask_qty_sum) {
            (Some(b), Some(a)) => {
                let total = b + a;
                ((b - a) / total.max(EPS), b.max(a).max(EPS), 0.0)
            }
            _ => (delta / bar.volume.max(EPS), mean_vol_prev.max(EPS), 1.0),
        };
        let body_norm = ((bar.close - bar.open).abs() / atr.max(EPS)).max(0.1);
        let absorption_score = (delta.abs() / wall_denom) / body_norm;

        let (oi_pct_change, is_oi_proxy) = match bar.open_interest {
            Some(oi) => {
                push_bounded(&mut self.oi_hist, oi, self.oi_lookback + 1);
                let pct = if self.oi_hist.len() > self.oi_lookback {
                    let prev = self.oi_hist.front().copied().unwrap_or(oi);
                    (oi - prev) / prev.max(EPS)
                } else {
                    0.0
                };
                (pct, 0.0)
            }
            None => (0.0, 1.0),
        };

        let bb_len = self.closes.len().min(self.bb_period);
        let bb_start = self.closes.len() - bb_len;
        let bb_sum: f64 = self.closes.iter().skip(bb_start).sum();
        let bb_mean = bb_sum / (bb_len as f64);
        let bb_var: f64 = self
            .closes
            .iter()
            .skip(bb_start)
            .map(|x| (x - bb_mean) * (x - bb_mean))
            .sum::<f64>()
            / (bb_len as f64);
        let bb_std = bb_var.sqrt();
        let bb_upper = bb_mean + self.bb_stddev * bb_std;
        let bb_lower = bb_mean - self.bb_stddev * bb_std;
        let (bb_pct_b, price_zscore) = if bb_std <= EPS {
            (0.5, 0.0)
        } else {
            (
                (bar.close - bb_lower) / (bb_upper - bb_lower).max(EPS),
                (bar.close - bb_mean) / bb_std,
            )
        };

        let rsi_div_signal = self.compute_divergence(bar.close, rsi, &self.rsi_hist);
        let cvd_div_signal = self.compute_divergence(bar.close, self.cvd, &self.cvd_hist);

        let candle_range = bar.high - bar.low;
        let (wick_upper_ratio, wick_lower_ratio) = if candle_range <= EPS {
            (0.0, 0.0)
        } else {
            (
                (bar.high - bar.open.max(bar.close)) / candle_range,
                (bar.open.min(bar.close) - bar.low) / candle_range,
            )
        };
        let exhaustion_wick_score =
            (wick_lower_ratio - wick_upper_ratio) * vol_spike_ratio.min(5.0);

        let funding_zscore = if self.funding_hist.len() >= 2 {
            let fn_len = self.funding_hist.len() as f64;
            let f_mean: f64 = self.funding_hist.iter().sum::<f64>() / fn_len;
            let f_var: f64 = self
                .funding_hist
                .iter()
                .map(|x| (x - f_mean) * (x - f_mean))
                .sum::<f64>()
                / fn_len;
            let f_std = f_var.sqrt();
            if f_std <= EPS {
                0.0
            } else {
                (self.last_funding_rate - f_mean) / f_std
            }
        } else {
            0.0
        };

        push_bounded(&mut self.volumes_prev, bar.volume, self.vol_lookback);
        let warmup_complete = if self.bar_count >= self.warmup_bars {
            1.0
        } else {
            0.0
        };

        FeatureVector {
            ema_fast: ema_f,
            ema_mid: ema_m,
            ema_slow: ema_s,
            ema_spread_norm,
            vwap,
            vwap_slope,
            adx,
            roc,
            vol_spike_ratio,
            obi,
            cvd: self.cvd,
            cvd_slope,
            oi_pct_change,
            bb_upper,
            bb_lower,
            bb_pct_b,
            bb_dist_sigma: price_zscore,
            price_zscore,
            rsi,
            rsi_div_signal,
            cvd_div_signal,
            wick_upper_ratio,
            wick_lower_ratio,
            exhaustion_wick_score,
            absorption_score,
            funding_rate: self.last_funding_rate,
            funding_zscore,
            atr,
            atr_bps,
            is_l2_proxy,
            is_oi_proxy,
            warmup_complete,
        }
    }
}

/// Deterministic rule-based baseline signal matching `research/backtest/baseline.py`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct SimpleSignal {
    pub side: SignalSide,
    pub strategy: SignalStrategy,
    pub order_kind: SignalOrderKind,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SignalSide {
    Long,
    Short,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SignalStrategy {
    Trend,
    Reversal,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SignalOrderKind {
    Maker,
    Taker,
}

/// Evaluate the deterministic rule-based baseline (mirrors Python `build_baseline_signal_fn`).
pub fn evaluate_baseline_signal(
    bar: &BarInput,
    feat: &FeatureVector,
    cfg: &StrategiesConfig,
    mode: &str,
) -> Option<SimpleSignal> {
    if feat.warmup_complete < 1.0 || feat.atr <= 0.0 {
        return None;
    }
    let trend_enabled = cfg.trend.enabled && matches!(mode, "auto" | "trend");
    let rev_enabled = cfg.reversal.enabled && matches!(mode, "auto" | "reversal");

    if trend_enabled && feat.adx >= 20.0 {
        if feat.ema_fast > feat.ema_mid
            && feat.ema_mid > feat.ema_slow
            && feat.roc > 0.0
            && feat.vwap_slope > 0.0
            && feat.cvd_slope > 0.0
            && feat.obi > 0.0
        {
            return Some(SimpleSignal {
                side: SignalSide::Long,
                strategy: SignalStrategy::Trend,
                order_kind: SignalOrderKind::Taker,
            });
        }
        if feat.ema_fast < feat.ema_mid
            && feat.ema_mid < feat.ema_slow
            && feat.roc < 0.0
            && feat.vwap_slope < 0.0
            && feat.cvd_slope < 0.0
            && feat.obi < 0.0
        {
            return Some(SimpleSignal {
                side: SignalSide::Short,
                strategy: SignalStrategy::Trend,
                order_kind: SignalOrderKind::Taker,
            });
        }
    }

    if rev_enabled {
        let has_bull_div = feat.rsi_div_signal > 0.0 || feat.cvd_div_signal > 0.0;
        let has_bear_div = feat.rsi_div_signal < 0.0 || feat.cvd_div_signal < 0.0;
        if feat.price_zscore <= -cfg.reversal.bb_stddev
            && feat.exhaustion_wick_score >= 0.5
            && has_bull_div
            && feat.vwap > bar.close
        {
            return Some(SimpleSignal {
                side: SignalSide::Long,
                strategy: SignalStrategy::Reversal,
                order_kind: SignalOrderKind::Maker,
            });
        }
        if feat.price_zscore >= cfg.reversal.bb_stddev
            && feat.exhaustion_wick_score <= -0.5
            && has_bear_div
            && feat.vwap < bar.close
        {
            return Some(SimpleSignal {
                side: SignalSide::Short,
                strategy: SignalStrategy::Reversal,
                order_kind: SignalOrderKind::Maker,
            });
        }
    }
    None
}
