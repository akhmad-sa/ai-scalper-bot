"""Strictly causal, incremental feature engine matching docs/FEATURE_SPEC.md (v1.0).

All calculations operate bar-by-bar in IEEE-754 float64 using only information
available up to the current bar close (`<= t`). When recorded L2 depth or Open
Interest data is unavailable, explicit proxy fallbacks are activated and flagged
via `is_l2_proxy` / `is_oi_proxy`.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

from scalper_research.config import StrategiesConfig

EPS = 1e-12
MS_PER_DAY = 86_400_000

FEATURE_NAMES: tuple[str, ...] = (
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
)


@dataclass(frozen=True)
class BarInput:
    """Single closed bar fed into the incremental feature engine."""

    exchange_ts_ms: int
    close_ts_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    taker_buy_volume: float
    # Optional live microstructure inputs (None -> documented fallback proxy)
    l2_bid_qty_sum: float | None = None
    l2_ask_qty_sum: float | None = None
    open_interest: float | None = None
    # Latest funding event known at or before `close_ts_ms` (if newly settled)
    funding_rate_event: float | None = None


class _Ema:
    def __init__(self, period: int) -> None:
        self.alpha = 2.0 / (period + 1.0)
        self.value: float | None = None

    def update(self, x: float) -> float:
        if self.value is None:
            self.value = x
        else:
            self.value = self.alpha * x + (1.0 - self.alpha) * self.value
        return self.value


class _WilderAtr:
    def __init__(self, period: int) -> None:
        self.period = period
        self.prev_close: float | None = None
        self.value: float | None = None
        self._seed_sum = 0.0
        self._count = 0

    def update(self, high: float, low: float, close: float) -> float:
        if self.prev_close is None:
            tr = high - low
        else:
            tr = max(
                high - low,
                abs(high - self.prev_close),
                abs(low - self.prev_close),
            )
        self.prev_close = close
        self._count += 1

        if self._count < self.period:
            self._seed_sum += tr
            return self._seed_sum / self._count
        if self._count == self.period:
            self._seed_sum += tr
            self.value = self._seed_sum / self.period
            return self.value

        assert self.value is not None
        self.value = (self.value * (self.period - 1) + tr) / self.period
        return self.value


class _WilderRsi:
    def __init__(self, period: int) -> None:
        self.period = period
        self.prev_close: float | None = None
        self.avg_gain: float | None = None
        self.avg_loss: float | None = None
        self._gain_sum = 0.0
        self._loss_sum = 0.0
        self._count = 0

    def update(self, close: float) -> float:
        if self.prev_close is None:
            self.prev_close = close
            return 50.0

        diff = close - self.prev_close
        self.prev_close = close
        gain = diff if diff > 0.0 else 0.0
        loss = -diff if diff < 0.0 else 0.0
        self._count += 1

        if self._count < self.period:
            self._gain_sum += gain
            self._loss_sum += loss
            return 50.0
        if self._count == self.period:
            self._gain_sum += gain
            self._loss_sum += loss
            self.avg_gain = self._gain_sum / self.period
            self.avg_loss = self._loss_sum / self.period
        else:
            assert self.avg_gain is not None and self.avg_loss is not None
            self.avg_gain = (self.avg_gain * (self.period - 1) + gain) / self.period
            self.avg_loss = (self.avg_loss * (self.period - 1) + loss) / self.period

        assert self.avg_gain is not None and self.avg_loss is not None
        if self.avg_gain == 0.0 and self.avg_loss == 0.0:
            return 50.0
        if self.avg_loss == 0.0:
            return 100.0
        rs = self.avg_gain / self.avg_loss
        return 100.0 - (100.0 / (1.0 + rs))


class _WilderAdx:
    def __init__(self, period: int) -> None:
        self.period = period
        self.prev_high: float | None = None
        self.prev_low: float | None = None
        self.prev_close: float | None = None
        self._tr_smooth: float | None = None
        self._plus_dm_smooth: float | None = None
        self._minus_dm_smooth: float | None = None
        self._dx_seed: list[float] = []
        self._tr_seed = 0.0
        self._plus_seed = 0.0
        self._minus_seed = 0.0
        self._count = 0
        self.value = 0.0

    def update(self, high: float, low: float, close: float) -> float:
        if self.prev_high is None or self.prev_low is None or self.prev_close is None:
            self.prev_high = high
            self.prev_low = low
            self.prev_close = close
            return 0.0

        up_move = high - self.prev_high
        down_move = self.prev_low - low
        plus_dm = up_move if (up_move > down_move and up_move > 0.0) else 0.0
        minus_dm = down_move if (down_move > up_move and down_move > 0.0) else 0.0
        tr = max(
            high - low,
            abs(high - self.prev_close),
            abs(low - self.prev_close),
        )
        self.prev_high = high
        self.prev_low = low
        self.prev_close = close
        self._count += 1

        if self._count < self.period:
            self._tr_seed += tr
            self._plus_seed += plus_dm
            self._minus_seed += minus_dm
            return 0.0

        if self._count == self.period:
            self._tr_smooth = self._tr_seed + tr
            self._plus_dm_smooth = self._plus_seed + plus_dm
            self._minus_dm_smooth = self._minus_seed + minus_dm
        else:
            assert (
                self._tr_smooth is not None
                and self._plus_dm_smooth is not None
                and self._minus_dm_smooth is not None
            )
            self._tr_smooth = self._tr_smooth - (self._tr_smooth / self.period) + tr
            self._plus_dm_smooth = (
                self._plus_dm_smooth - (self._plus_dm_smooth / self.period) + plus_dm
            )
            self._minus_dm_smooth = (
                self._minus_dm_smooth - (self._minus_dm_smooth / self.period) + minus_dm
            )

        assert (
            self._tr_smooth is not None
            and self._plus_dm_smooth is not None
            and self._minus_dm_smooth is not None
        )
        if self._tr_smooth <= EPS:
            dx = 0.0
        else:
            plus_di = 100.0 * self._plus_dm_smooth / self._tr_smooth
            minus_di = 100.0 * self._minus_dm_smooth / self._tr_smooth
            denom = plus_di + minus_di
            dx = 0.0 if denom <= EPS else 100.0 * abs(plus_di - minus_di) / denom

        if self.value == 0.0 and len(self._dx_seed) < self.period:
            self._dx_seed.append(dx)
            if len(self._dx_seed) == self.period:
                self.value = sum(self._dx_seed) / self.period
            return self.value

        self.value = (self.value * (self.period - 1) + dx) / self.period
        return self.value


class IncrementalFeatureEngine:
    """Computes Trend & Reversal feature vectors incrementally without look-ahead bias."""

    def __init__(
        self,
        *,
        ema_periods: tuple[int, int, int] = (9, 21, 50),
        adx_period: int = 14,
        roc_period: int = 10,
        atr_period: int = 14,
        bb_period: int = 20,
        bb_stddev: float = 2.5,
        rsi_period: int = 14,
        slope_lookback: int = 5,
        vol_lookback: int = 20,
        div_lookback: int = 10,
        oi_lookback: int = 5,
        funding_window: int = 30,
    ) -> None:
        self.ema_fast = _Ema(ema_periods[0])
        self.ema_mid = _Ema(ema_periods[1])
        self.ema_slow = _Ema(ema_periods[2])
        self.adx_ind = _WilderAdx(adx_period)
        self.atr_ind = _WilderAtr(atr_period)
        self.rsi_ind = _WilderRsi(rsi_period)

        self.roc_period = roc_period
        self.bb_period = bb_period
        self.bb_stddev = bb_stddev
        self.slope_lookback = slope_lookback
        self.vol_lookback = vol_lookback
        self.div_lookback = div_lookback
        self.oi_lookback = oi_lookback
        self.warmup_bars = max(ema_periods[2], adx_period * 2, bb_period, atr_period * 2, 21)

        self._bar_count = 0
        self._active_day: int | None = None
        self._cum_pv = 0.0
        self._cum_vol = 0.0
        self._cvd = 0.0

        self._closes: deque[float] = deque(maxlen=max(roc_period, bb_period, div_lookback) + 1)
        self._volumes_prev: deque[float] = deque(maxlen=vol_lookback)
        self._vwap_hist: deque[float] = deque(maxlen=slope_lookback + 1)
        self._cvd_hist: deque[float] = deque(maxlen=max(slope_lookback, div_lookback) + 1)
        self._rsi_hist: deque[float] = deque(maxlen=div_lookback + 1)
        self._oi_hist: deque[float] = deque(maxlen=oi_lookback + 1)

        self._last_funding_rate = 0.0
        self._funding_hist: deque[float] = deque(maxlen=funding_window)

    @classmethod
    def from_strategies_config(cls, cfg: StrategiesConfig) -> IncrementalFeatureEngine:
        ema = cfg.trend.ema_periods
        return cls(
            ema_periods=(ema[0], ema[1], ema[2]),
            adx_period=cfg.trend.adx_period,
            roc_period=cfg.trend.roc_period,
            atr_period=cfg.trend.atr_period,
            bb_period=cfg.reversal.bb_period,
            bb_stddev=cfg.reversal.bb_stddev,
            rsi_period=cfg.reversal.rsi_period,
        )

    def _compute_divergence(self, close: float, osc_val: float, osc_hist: deque[float]) -> float:
        if len(self._closes) < self.div_lookback + 1 or len(osc_hist) < self.div_lookback + 1:
            return 0.0
        prev_closes = list(self._closes)[-self.div_lookback - 1 : -1]
        prev_osc = list(osc_hist)[-self.div_lookback - 1 : -1]

        min_idx = min(range(len(prev_closes)), key=prev_closes.__getitem__)
        max_idx = max(range(len(prev_closes)), key=prev_closes.__getitem__)

        if close < prev_closes[min_idx] and osc_val > prev_osc[min_idx]:
            return 1.0
        if close > prev_closes[max_idx] and osc_val < prev_osc[max_idx]:
            return -1.0
        return 0.0

    def update(self, bar: BarInput) -> dict[str, float]:
        """Advance state by one closed bar and return the causal feature vector."""
        self._bar_count += 1
        utc_day = bar.exchange_ts_ms // MS_PER_DAY
        if self._active_day is None or utc_day != self._active_day:
            self._active_day = utc_day
            self._cum_pv = 0.0
            self._cum_vol = 0.0
            self._cvd = 0.0
            self._vwap_hist.clear()
            self._cvd_hist.clear()

        if bar.funding_rate_event is not None:
            self._last_funding_rate = bar.funding_rate_event
            self._funding_hist.append(bar.funding_rate_event)

        # Previous-window mean volume (excludes current bar to preserve spike magnitude).
        mean_vol_prev = (
            sum(self._volumes_prev) / len(self._volumes_prev) if self._volumes_prev else 0.0
        )
        vol_spike_ratio = (bar.volume / mean_vol_prev) if mean_vol_prev > EPS else 1.0

        # EMAs
        ema_f = self.ema_fast.update(bar.close)
        ema_m = self.ema_mid.update(bar.close)
        ema_s = self.ema_slow.update(bar.close)
        ema_spread_norm = (ema_f - ema_s) / max(bar.close, EPS)

        # Anchored daily VWAP & slope
        typical_price = (bar.high + bar.low + bar.close) / 3.0
        self._cum_pv += typical_price * bar.volume
        self._cum_vol += bar.volume
        vwap = (self._cum_pv / self._cum_vol) if self._cum_vol > EPS else bar.close
        self._vwap_hist.append(vwap)
        if len(self._vwap_hist) >= self.slope_lookback + 1:
            vwap_slope = (vwap - self._vwap_hist[0]) / max(bar.close, EPS)
        else:
            vwap_slope = 0.0

        # ADX, ATR, RSI
        adx = self.adx_ind.update(bar.high, bar.low, bar.close)
        atr = self.atr_ind.update(bar.high, bar.low, bar.close)
        atr_bps = (atr / max(bar.close, EPS)) * 10_000.0
        rsi = self.rsi_ind.update(bar.close)

        # Store current close/rsi/cvd before lookbacks using slice [-k-1:-1].
        self._closes.append(bar.close)
        self._rsi_hist.append(rsi)

        # ROC
        if len(self._closes) >= self.roc_period + 1:
            prev_close_roc = self._closes[-self.roc_period - 1]
            roc = (bar.close - prev_close_roc) / max(prev_close_roc, EPS)
        else:
            roc = 0.0

        # Taker delta & CVD
        taker_sell = max(bar.volume - bar.taker_buy_volume, 0.0)
        delta = bar.taker_buy_volume - taker_sell
        self._cvd += delta
        self._cvd_hist.append(self._cvd)
        if len(self._cvd_hist) >= self.slope_lookback + 1 and mean_vol_prev > EPS:
            cvd_slope = (self._cvd - self._cvd_hist[-self.slope_lookback - 1]) / (
                mean_vol_prev * self.slope_lookback
            )
        else:
            cvd_slope = 0.0

        # OBI & Absorption (real L2 vs explicit fallback proxy)
        has_l2 = bar.l2_bid_qty_sum is not None and bar.l2_ask_qty_sum is not None
        if has_l2:
            assert bar.l2_bid_qty_sum is not None and bar.l2_ask_qty_sum is not None
            total_l2 = bar.l2_bid_qty_sum + bar.l2_ask_qty_sum
            obi = (bar.l2_bid_qty_sum - bar.l2_ask_qty_sum) / max(total_l2, EPS)
            wall_denom = max(max(bar.l2_bid_qty_sum, bar.l2_ask_qty_sum), EPS)
            is_l2_proxy = 0.0
        else:
            obi = delta / max(bar.volume, EPS)
            wall_denom = max(mean_vol_prev, EPS)
            is_l2_proxy = 1.0

        body_norm = max(abs(bar.close - bar.open) / max(atr, EPS), 0.1)
        absorption_score = (abs(delta) / wall_denom) / body_norm

        # Open Interest change (real OI vs explicit neutral fallback)
        if bar.open_interest is not None:
            self._oi_hist.append(bar.open_interest)
            if len(self._oi_hist) >= self.oi_lookback + 1:
                prev_oi = self._oi_hist[0]
                oi_pct_change = (bar.open_interest - prev_oi) / max(prev_oi, EPS)
            else:
                oi_pct_change = 0.0
            is_oi_proxy = 0.0
        else:
            oi_pct_change = 0.0
            is_oi_proxy = 1.0

        # Bollinger Bands & price Z-score
        bb_vals = list(self._closes)[-self.bb_period :]
        bb_mean = sum(bb_vals) / len(bb_vals)
        bb_var = sum((x - bb_mean) ** 2 for x in bb_vals) / len(bb_vals)
        bb_std = math.sqrt(bb_var)
        bb_upper = bb_mean + self.bb_stddev * bb_std
        bb_lower = bb_mean - self.bb_stddev * bb_std
        if bb_std <= EPS:
            bb_pct_b = 0.5
            price_zscore = 0.0
        else:
            bb_pct_b = (bar.close - bb_lower) / max(bb_upper - bb_lower, EPS)
            price_zscore = (bar.close - bb_mean) / bb_std

        # Divergences (strictly causal)
        rsi_div_signal = self._compute_divergence(bar.close, rsi, self._rsi_hist)
        cvd_div_signal = self._compute_divergence(bar.close, self._cvd, self._cvd_hist)

        # Exhaustion wick ratios
        candle_range = bar.high - bar.low
        if candle_range <= EPS:
            wick_upper_ratio = 0.0
            wick_lower_ratio = 0.0
        else:
            wick_upper_ratio = (bar.high - max(bar.open, bar.close)) / candle_range
            wick_lower_ratio = (min(bar.open, bar.close) - bar.low) / candle_range
        exhaustion_wick_score = (wick_lower_ratio - wick_upper_ratio) * min(vol_spike_ratio, 5.0)

        # Funding rate z-score
        if len(self._funding_hist) >= 2:
            f_mean = sum(self._funding_hist) / len(self._funding_hist)
            f_var = sum((x - f_mean) ** 2 for x in self._funding_hist) / len(self._funding_hist)
            f_std = math.sqrt(f_var)
            funding_zscore = 0.0 if f_std <= EPS else (self._last_funding_rate - f_mean) / f_std
        else:
            funding_zscore = 0.0

        # Update previous volume buffer AFTER using it for current bar spike ratio.
        self._volumes_prev.append(bar.volume)

        warmup_complete = 1.0 if self._bar_count >= self.warmup_bars else 0.0

        return {
            "ema_fast": ema_f,
            "ema_mid": ema_m,
            "ema_slow": ema_s,
            "ema_spread_norm": ema_spread_norm,
            "vwap": vwap,
            "vwap_slope": vwap_slope,
            "adx": adx,
            "roc": roc,
            "vol_spike_ratio": vol_spike_ratio,
            "obi": obi,
            "cvd": self._cvd,
            "cvd_slope": cvd_slope,
            "oi_pct_change": oi_pct_change,
            "bb_upper": bb_upper,
            "bb_lower": bb_lower,
            "bb_pct_b": bb_pct_b,
            "bb_dist_sigma": price_zscore,
            "price_zscore": price_zscore,
            "rsi": rsi,
            "rsi_div_signal": rsi_div_signal,
            "cvd_div_signal": cvd_div_signal,
            "wick_upper_ratio": wick_upper_ratio,
            "wick_lower_ratio": wick_lower_ratio,
            "exhaustion_wick_score": exhaustion_wick_score,
            "absorption_score": absorption_score,
            "funding_rate": self._last_funding_rate,
            "funding_zscore": funding_zscore,
            "atr": atr,
            "atr_bps": atr_bps,
            "is_l2_proxy": is_l2_proxy,
            "is_oi_proxy": is_oi_proxy,
            "warmup_complete": warmup_complete,
        }
