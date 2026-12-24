"""Tests ensuring invalid configuration files are rejected with clear errors."""

from pathlib import Path
from shutil import copyfile

import pytest

from scalper_research import ConfigError, load_app_config

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"
YAML_FILES = ("assets.yaml", "strategies.yaml", "risk.yaml", "logging.yaml")


def _copy_configs(dst: Path) -> None:
    for name in YAML_FILES:
        copyfile(CONFIG_DIR / name, dst / name)


def _replace_once(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, f"pattern not found in {path.name}: {old!r}"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def test_rejects_unknown_field(tmp_path: Path) -> None:
    _copy_configs(tmp_path)
    logging_yaml = tmp_path / "logging.yaml"
    logging_yaml.write_text(
        logging_yaml.read_text(encoding="utf-8") + "\nunexpected_key: true\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="logging.yaml"):
        load_app_config(tmp_path)


def test_rejects_invalid_and_duplicate_symbol(tmp_path: Path) -> None:
    _copy_configs(tmp_path)
    _replace_once(tmp_path / "assets.yaml", '"ETHUSDT"', '"BTCUSDT"')
    with pytest.raises(ConfigError, match="duplicate symbol"):
        load_app_config(tmp_path)

    _replace_once(tmp_path / "assets.yaml", '"BTCUSDT"', '"btcusdt"')
    with pytest.raises(ConfigError, match="invalid symbol"):
        load_app_config(tmp_path)


def test_rejects_invalid_leverage_and_notional(tmp_path: Path) -> None:
    _copy_configs(tmp_path)
    _replace_once(tmp_path / "assets.yaml", "leverage: 10", "leverage: 200")
    with pytest.raises(ConfigError, match="assets.yaml"):
        load_app_config(tmp_path)

    _copy_configs(tmp_path)
    _replace_once(tmp_path / "assets.yaml", "max_notional_usd: 1000.0", "max_notional_usd: 0.0")
    with pytest.raises(ConfigError, match="max_notional_usd"):
        load_app_config(tmp_path)


def test_rejects_invalid_strategy_settings(tmp_path: Path) -> None:
    _copy_configs(tmp_path)
    _replace_once(
        tmp_path / "strategies.yaml",
        "depth_update_speed_ms: 100",
        "depth_update_speed_ms: 50",
    )
    with pytest.raises(ConfigError, match="strategies.yaml"):
        load_app_config(tmp_path)

    _copy_configs(tmp_path)
    _replace_once(
        tmp_path / "strategies.yaml",
        "ema_periods: [9, 21, 50]",
        "ema_periods: [21, 9, 50]",
    )
    with pytest.raises(ConfigError, match="ema_periods"):
        load_app_config(tmp_path)

    _copy_configs(tmp_path)
    _replace_once(tmp_path / "strategies.yaml", "prob_threshold: 0.70", "prob_threshold: 1.0")
    with pytest.raises(ConfigError, match="prob_threshold"):
        load_app_config(tmp_path)


def test_rejects_kelly_when_disabled_and_excess_order_rate(tmp_path: Path) -> None:
    _copy_configs(tmp_path)
    _replace_once(tmp_path / "risk.yaml", 'method: "atr"', 'method: "fractional_kelly"')
    with pytest.raises(ConfigError, match="fractional_kelly"):
        load_app_config(tmp_path)

    _copy_configs(tmp_path)
    _replace_once(
        tmp_path / "risk.yaml",
        "max_order_rate_per_10s: 20",
        "max_order_rate_per_10s: 301",
    )
    with pytest.raises(ConfigError, match="risk.yaml"):
        load_app_config(tmp_path)


def test_rejects_empty_logging_output_dir(tmp_path: Path) -> None:
    _copy_configs(tmp_path)
    _replace_once(tmp_path / "logging.yaml", 'output_dir: "data/logs"', 'output_dir: "   "')
    with pytest.raises(ConfigError, match="output_dir"):
        load_app_config(tmp_path)
