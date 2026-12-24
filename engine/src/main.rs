//! P1 entry point: load and validate configuration files, then exit cleanly.
//! Full runtime execution loop is added in P6+.

use std::env;
use std::path::PathBuf;
use std::process::ExitCode;

use scalper_engine::config::AppConfig;

fn parse_config_dir(args: impl Iterator<Item = String>) -> Result<PathBuf, String> {
    let mut dir = PathBuf::from("../config");
    let mut iter = args;
    while let Some(arg) = iter.next() {
        if arg == "--config-dir" {
            let value = iter
                .next()
                .ok_or_else(|| "missing path after `--config-dir`".to_string())?;
            dir = PathBuf::from(value);
        } else if arg == "--help" || arg == "-h" {
            return Err("usage: scalper-engine [--config-dir <PATH>]".to_string());
        } else {
            return Err(format!("unknown argument `{arg}`"));
        }
    }
    Ok(dir)
}

fn main() -> ExitCode {
    let config_dir = match parse_config_dir(env::args().skip(1)) {
        Ok(dir) => dir,
        Err(msg) => {
            eprintln!("{msg}");
            return ExitCode::FAILURE;
        }
    };

    let mode = env::var("TRADING_MODE").unwrap_or_else(|_| "paper".to_string());
    if mode != "paper" && mode != "demo" {
        eprintln!("invalid TRADING_MODE `{mode}`: only `paper` and `demo` are allowed in MVP");
        return ExitCode::FAILURE;
    }

    match AppConfig::load_from_dir(&config_dir) {
        Ok(cfg) => {
            let active_assets: Vec<&str> = cfg
                .assets
                .assets
                .iter()
                .filter(|a| a.enabled)
                .map(|a| a.symbol.as_str())
                .collect();
            println!(
                "config OK | mode={mode} | position_mode={:?} | margin_mode={:?} | bar_timeframe={:?} | active_assets={active_assets:?}",
                cfg.assets.account.position_mode,
                cfg.assets.account.margin_mode,
                cfg.strategies.data.bar_timeframe,
            );
            ExitCode::SUCCESS
        }
        Err(err) => {
            eprintln!("config validation failed: {err}");
            ExitCode::FAILURE
        }
    }
}
