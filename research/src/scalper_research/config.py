"""Strongly-typed configuration loader and strict validator.

Validation rules in this module must stay identical to
`engine/src/config.rs`. Unknown fields are forbidden to prevent silent typos.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Literal, TypeVar

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

T = TypeVar("T", bound=BaseModel)


class ConfigError(ValueError):
    """Raised when a configuration file cannot be read, parsed, or validated."""


class StrictModel(BaseModel):
    """Base model forbidding unknown keys and coercing strictly."""

    model_config = ConfigDict(extra="forbid", frozen=True)


# ============================================================================
# assets.yaml
# ============================================================================


class AccountConfig(StrictModel):
    position_mode: Literal["one_way", "hedge"]
    margin_mode: Literal["cross", "isolated"]


class AssetEntry(StrictModel):
    symbol: str
    enabled: bool
    leverage: int = Field(ge=1, le=125)
    max_notional_usd: float
    strategy_override: Literal["auto", "trend", "reversal"]

    @field_validator("symbol")
    @classmethod
    def validate_symbol(cls, value: str) -> str:
        if not value.isascii() or not value.isalnum() or value != value.upper():
            raise ValueError(
                f"invalid symbol `{value}`: must be uppercase alphanumeric ending with `USDT`"
            )
        if not value.endswith("USDT") or len(value) <= 4:
            raise ValueError(
                f"invalid symbol `{value}`: must be uppercase alphanumeric ending with `USDT`"
            )
        return value

    @field_validator("max_notional_usd")
    @classmethod
    def validate_max_notional(cls, value: float) -> float:
        if not math.isfinite(value) or value <= 0.0:
            raise ValueError(f"`max_notional_usd` must be finite and > 0, got {value}")
        return value


class AssetsConfig(StrictModel):
    account: AccountConfig
    assets: list[AssetEntry] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_unique_symbols(self) -> AssetsConfig:
        seen: set[str] = set()
        for entry in self.assets:
            if entry.symbol in seen:
                raise ValueError(f"duplicate symbol `{entry.symbol}`")
            seen.add(entry.symbol)
        return self


# ============================================================================
# strategies.yaml
# ============================================================================


class DataConfig(StrictModel):
    bar_timeframe: Literal["1s", "5s", "15s", "1m", "5m"]
    orderbook_depth_levels: int = Field(ge=5, le=100)
    depth_update_speed_ms: Literal[100, 250, 500]
    oi_poll_interval_sec: int = Field(ge=5, le=300)


class FeeConfig(StrictModel):
    maker_bps: float
    taker_bps: float
    bnb_discount_enabled: bool

    @field_validator("maker_bps", "taker_bps")
    @classmethod
    def validate_fee(cls, value: float) -> float:
        if not math.isfinite(value) or value < 0.0:
            raise ValueError(f"fee bps must be finite and >= 0, got {value}")
        return value


class RegimeConfig(StrictModel):
    extreme_volatility_blocks_entry: bool
    flat_on_unknown_regime: bool


class TrendStrategyConfig(StrictModel):
    enabled: bool
    prob_threshold: float
    entry_order_type: Literal["ioc", "market", "aggressive_limit"]
    ema_periods: list[int]
    adx_period: int = Field(ge=2)
    roc_period: int = Field(ge=1)
    atr_period: int = Field(ge=2)
    trailing_atr_mult: float
    max_hold_bars: int = Field(ge=1)

    @field_validator("prob_threshold")
    @classmethod
    def validate_prob(cls, value: float) -> float:
        if not math.isfinite(value) or value <= 0.0 or value >= 1.0:
            raise ValueError(f"`trend.prob_threshold` must be in (0, 1), got {value}")
        return value

    @field_validator("ema_periods")
    @classmethod
    def validate_ema_periods(cls, value: list[int]) -> list[int]:
        if len(value) != 3 or any(p < 1 for p in value):
            raise ValueError("`trend.ema_periods` must contain exactly 3 positive integers")
        if not (value[0] < value[1] < value[2]):
            raise ValueError("`trend.ema_periods` must be strictly increasing (fast < mid < slow)")
        return value

    @field_validator("trailing_atr_mult")
    @classmethod
    def validate_trailing_mult(cls, value: float) -> float:
        if not math.isfinite(value) or value <= 0.0:
            raise ValueError("`trend.trailing_atr_mult` must be finite and > 0")
        return value


class ReversalStrategyConfig(StrictModel):
    enabled: bool
    prob_threshold: float
    entry_order_type: Literal["post_only", "ioc"]
    bb_period: int = Field(ge=2)
    bb_stddev: float
    rsi_period: int = Field(ge=2)
    stop_atr_mult: float
    post_only_max_chase: int = Field(ge=0, le=10)
    post_only_chase_interval_ms: int = Field(ge=50)
    max_hold_bars: int = Field(ge=1)

    @field_validator("prob_threshold")
    @classmethod
    def validate_prob(cls, value: float) -> float:
        if not math.isfinite(value) or value <= 0.0 or value >= 1.0:
            raise ValueError(f"`reversal.prob_threshold` must be in (0, 1), got {value}")
        return value

    @field_validator("bb_stddev", "stop_atr_mult")
    @classmethod
    def validate_positive_finite(cls, value: float) -> float:
        if not math.isfinite(value) or value <= 0.0:
            raise ValueError(f"parameter must be finite and > 0, got {value}")
        return value


class StrategiesConfig(StrictModel):
    data: DataConfig
    fees: FeeConfig
    regime: RegimeConfig
    trend: TrendStrategyConfig
    reversal: ReversalStrategyConfig


# ============================================================================
# risk.yaml
# ============================================================================


class SizingConfig(StrictModel):
    method: Literal["atr", "fractional_kelly"]
    risk_per_trade_pct: float
    fractional_kelly_enabled: bool
    fractional_kelly_fraction: float

    @field_validator("risk_per_trade_pct")
    @classmethod
    def validate_risk_pct(cls, value: float) -> float:
        if not math.isfinite(value) or value <= 0.0 or value > 5.0:
            raise ValueError(f"`sizing.risk_per_trade_pct` must be in (0, 5.0], got {value}")
        return value

    @field_validator("fractional_kelly_fraction")
    @classmethod
    def validate_kelly_fraction(cls, value: float) -> float:
        if not math.isfinite(value) or value <= 0.0 or value > 0.5:
            raise ValueError(f"`sizing.fractional_kelly_fraction` must be in (0, 0.5], got {value}")
        return value

    @model_validator(mode="after")
    def validate_kelly_gate(self) -> SizingConfig:
        if self.method == "fractional_kelly" and not self.fractional_kelly_enabled:
            raise ValueError(
                "`sizing.method` cannot be `fractional_kelly` while "
                "`fractional_kelly_enabled` is false"
            )
        return self


class RiskLimitsConfig(StrictModel):
    daily_max_drawdown_pct: float
    max_open_positions: int = Field(ge=1)
    max_total_notional_usd: float
    slippage_cap_bps: float
    max_spread_bps: float
    max_order_rate_per_10s: int = Field(ge=1, le=300)
    max_data_staleness_ms: int = Field(ge=1)

    @field_validator("daily_max_drawdown_pct")
    @classmethod
    def validate_drawdown(cls, value: float) -> float:
        if not math.isfinite(value) or value <= 0.0 or value > 20.0:
            raise ValueError(f"`limits.daily_max_drawdown_pct` must be in (0, 20.0], got {value}")
        return value

    @field_validator("max_total_notional_usd", "slippage_cap_bps", "max_spread_bps")
    @classmethod
    def validate_positive_finite(cls, value: float) -> float:
        if not math.isfinite(value) or value <= 0.0:
            raise ValueError(f"limit value must be finite and > 0, got {value}")
        return value


class CooldownConfig(StrictModel):
    consecutive_loss_limit: int = Field(ge=1)
    cooldown_minutes: int = Field(ge=1)


class KillSwitchConfig(StrictModel):
    require_exchange_stop: bool
    emergency_close_order_type: Literal["market", "ioc"]


class RiskConfig(StrictModel):
    sizing: SizingConfig
    limits: RiskLimitsConfig
    cooldown: CooldownConfig
    kill_switch: KillSwitchConfig


# ============================================================================
# logging.yaml
# ============================================================================


class LoggingConfig(StrictModel):
    level: Literal["TRACE", "DEBUG", "INFO", "WARN", "ERROR"]
    format: Literal["json", "text"]
    output_dir: str
    rotation: Literal["hourly", "daily", "never"]
    max_file_size_mb: int = Field(ge=1)
    retention_days: int = Field(ge=1)
    async_buffer_size: int = Field(ge=64)

    @field_validator("output_dir")
    @classmethod
    def validate_output_dir(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("`output_dir` must not be empty")
        return value


# ============================================================================
# Bundle loader
# ============================================================================


class AppConfig(StrictModel):
    assets: AssetsConfig
    strategies: StrategiesConfig
    risk: RiskConfig
    logging: LoggingConfig


def _read_yaml_model(path: Path, model_cls: type[T]) -> T:
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"failed to read config file {path}: {exc}") from exc

    try:
        data = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"failed to parse YAML file {path}: {exc}") from exc

    if not isinstance(data, dict):
        raise ConfigError(f"invalid configuration in {path.name}: root must be a YAML mapping")

    try:
        return model_cls.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"invalid configuration in {path.name}: {exc}") from exc


def load_app_config(config_dir: Path | str) -> AppConfig:
    """Load and strictly validate all four YAML configuration files."""
    base = Path(config_dir)
    return AppConfig(
        assets=_read_yaml_model(base / "assets.yaml", AssetsConfig),
        strategies=_read_yaml_model(base / "strategies.yaml", StrategiesConfig),
        risk=_read_yaml_model(base / "risk.yaml", RiskConfig),
        logging=_read_yaml_model(base / "logging.yaml", LoggingConfig),
    )
