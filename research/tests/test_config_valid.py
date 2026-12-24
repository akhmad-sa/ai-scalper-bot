"""Tests verifying the repository's default config files are valid."""

from pathlib import Path

from scalper_research import load_app_config

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


def test_repository_configs_are_valid() -> None:
    cfg = load_app_config(CONFIG_DIR)

    assert cfg.assets.account.position_mode == "one_way"
    assert cfg.assets.account.margin_mode == "cross"
    assert cfg.strategies.data.bar_timeframe == "1m"
    assert cfg.strategies.fees.maker_bps == 2.0
    assert cfg.strategies.fees.taker_bps == 5.0
    assert cfg.strategies.fees.bnb_discount_enabled is False
    assert cfg.strategies.regime.extreme_volatility_blocks_entry is True
    assert cfg.risk.sizing.risk_per_trade_pct == 0.25
    assert cfg.risk.sizing.fractional_kelly_enabled is False
    assert cfg.risk.limits.daily_max_drawdown_pct == 2.0
    assert cfg.risk.limits.slippage_cap_bps == 5.0
    assert cfg.risk.cooldown.consecutive_loss_limit == 3
    assert cfg.risk.cooldown.cooldown_minutes == 30

    enabled = {a.symbol: a.enabled for a in cfg.assets.assets}
    assert enabled == {"BTCUSDT": True, "ETHUSDT": True, "SOLUSDT": False}
