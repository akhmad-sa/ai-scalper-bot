"""Rule-based baseline strategies (NO AI) for Trend and Reversal benchmarking."""

from __future__ import annotations

from scalper_research.backtest.engine import EntrySignal
from scalper_research.backtest.features import BarInput
from scalper_research.config import StrategiesConfig


def build_baseline_signal_fn(cfg: StrategiesConfig, *, mode: str = "auto"):
    """Return a deterministic causal signal function using no ML/AI."""
    bb_stddev = cfg.reversal.bb_stddev
    trail_mult = cfg.trend.trailing_atr_mult
    rev_stop_mult = cfg.reversal.stop_atr_mult
    trend_max_hold = cfg.trend.max_hold_bars
    rev_max_hold = cfg.reversal.max_hold_bars
    rev_chase = cfg.reversal.post_only_max_chase
    trend_enabled = cfg.trend.enabled and mode in ("auto", "trend")
    rev_enabled = cfg.reversal.enabled and mode in ("auto", "reversal")

    def _signal(_idx: int, bar: BarInput, feat: dict[str, float]) -> EntrySignal | None:
        if feat["warmup_complete"] < 1.0 or feat["atr"] <= 0.0:
            return None

        atr = feat["atr"]

        # Follow the Trend (rule-based momentum)
        if trend_enabled and feat["adx"] >= 20.0:
            bull_trend = (
                feat["ema_fast"] > feat["ema_mid"] > feat["ema_slow"]
                and feat["roc"] > 0.0
                and feat["vwap_slope"] > 0.0
                and feat["cvd_slope"] > 0.0
                and feat["obi"] > 0.0
            )
            bear_trend = (
                feat["ema_fast"] < feat["ema_mid"] < feat["ema_slow"]
                and feat["roc"] < 0.0
                and feat["vwap_slope"] < 0.0
                and feat["cvd_slope"] < 0.0
                and feat["obi"] < 0.0
            )
            if bull_trend:
                return EntrySignal(
                    side="long",
                    strategy="trend",
                    order_kind="taker",
                    stop_distance_price=trail_mult * atr,
                    trailing_atr_mult=trail_mult,
                    max_hold_bars=trend_max_hold,
                )
            if bear_trend:
                return EntrySignal(
                    side="short",
                    strategy="trend",
                    order_kind="taker",
                    stop_distance_price=trail_mult * atr,
                    trailing_atr_mult=trail_mult,
                    max_hold_bars=trend_max_hold,
                )

        # Reversal (mean reversion / liquidity sweep)
        if rev_enabled:
            has_bull_div = feat["rsi_div_signal"] > 0.0 or feat["cvd_div_signal"] > 0.0
            has_bear_div = feat["rsi_div_signal"] < 0.0 or feat["cvd_div_signal"] < 0.0

            if (
                feat["price_zscore"] <= -bb_stddev
                and feat["exhaustion_wick_score"] >= 0.5
                and has_bull_div
                and feat["vwap"] > bar.close
            ):
                return EntrySignal(
                    side="long",
                    strategy="reversal",
                    order_kind="maker",
                    stop_distance_price=rev_stop_mult * atr,
                    take_profit_price=feat["vwap"],
                    limit_price=bar.close,
                    max_hold_bars=rev_max_hold,
                    max_chase_bars=rev_chase,
                )
            if (
                feat["price_zscore"] >= bb_stddev
                and feat["exhaustion_wick_score"] <= -0.5
                and has_bear_div
                and feat["vwap"] < bar.close
            ):
                return EntrySignal(
                    side="short",
                    strategy="reversal",
                    order_kind="maker",
                    stop_distance_price=rev_stop_mult * atr,
                    take_profit_price=feat["vwap"],
                    limit_price=bar.close,
                    max_hold_bars=rev_max_hold,
                    max_chase_bars=rev_chase,
                )

        return None

    return _signal
