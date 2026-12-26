//! P6 Engine entry point (strictly locked to `paper` mode — no real/testnet orders).
//!
//! Supports:
//! - Default: load & validate configuration files
//! - `--replay <fixture.json>`: run full hot-path pipeline (parse, features, ONNX, risk+serialize)
//!   and report measured p50/p95/p99 latency histograms honestly
//! - `--live-paper`: connect read-only to routed Binance `/public` & `/market` WebSocket streams

use std::collections::HashMap;
use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::Instant;

use futures_util::StreamExt;
use serde::Deserialize;
use tokio_tungstenite::connect_async;

use scalper_engine::config::{AppConfig, LogLevel};
use scalper_engine::connectors::binance::BinanceUsdmAdapter;
use scalper_engine::connectors::ExchangeAdapter;
use scalper_engine::features::{evaluate_baseline_signal, BarInput, FeatureEngine};
use scalper_engine::inference::ModelSuite;
use scalper_engine::logging::AsyncLogger;
use scalper_engine::metrics::StageLatencies;
use scalper_engine::oms::exchange_filters::SymbolFilters;
use scalper_engine::oms::{serialize_order_payload, OrderRequest};
use scalper_engine::ring_buffer::RingBuffer;
use scalper_engine::risk::{PreTradeContext, RiskManager};

struct CliArgs {
    config_dir: PathBuf,
    models_dir: PathBuf,
    replay_path: Option<PathBuf>,
    live_paper: bool,
    live_duration_sec: u64,
    serve: bool,
}

fn parse_args(args: impl Iterator<Item = String>) -> Result<CliArgs, String> {
    let mut out = CliArgs {
        config_dir: PathBuf::from("../config"),
        models_dir: PathBuf::from("../models/active"),
        replay_path: None,
        live_paper: false,
        live_duration_sec: 15,
        serve: false,
    };
    let mut iter = args;
    while let Some(arg) = iter.next() {
        match arg.as_str() {
            "--config-dir" => {
                let v = iter
                    .next()
                    .ok_or_else(|| "missing path after `--config-dir`".to_string())?;
                out.config_dir = PathBuf::from(v);
            }
            "--models-dir" => {
                let v = iter
                    .next()
                    .ok_or_else(|| "missing path after `--models-dir`".to_string())?;
                out.models_dir = PathBuf::from(v);
            }
            "--replay" => {
                let v = iter
                    .next()
                    .ok_or_else(|| "missing path after `--replay`".to_string())?;
                out.replay_path = Some(PathBuf::from(v));
            }
            "--live-paper" => out.live_paper = true,
            "--serve" => out.serve = true,
            "--duration-sec" => {
                let v = iter
                    .next()
                    .ok_or_else(|| "missing number after `--duration-sec`".to_string())?;
                out.live_duration_sec = v
                    .parse::<u64>()
                    .map_err(|_| format!("invalid `--duration-sec`: {v}"))?;
            }
            "--help" | "-h" => {
                return Err(
                    "usage: scalper-engine [--config-dir PATH] [--models-dir PATH] [--replay FILE] [--live-paper --duration-sec N]"
                        .to_string(),
                );
            }
            other => return Err(format!("unknown argument `{other}`")),
        }
    }
    Ok(out)
}

#[derive(Deserialize)]
struct ReplayFixture {
    rows: Vec<ReplayRow>,
}

#[derive(Deserialize)]
struct ReplayRow {
    bar: BarInput,
}

fn default_btcusdt_filters() -> Result<SymbolFilters, String> {
    let sample = r#"{
        "symbols": [{
            "symbol": "BTCUSDT",
            "filters": [
                {"filterType": "PRICE_FILTER", "minPrice": "0.10", "maxPrice": "1000000.00", "tickSize": "0.10"},
                {"filterType": "LOT_SIZE", "minQty": "0.001", "maxQty": "1000.000", "stepSize": "0.001"},
                {"filterType": "MIN_NOTIONAL", "notional": "5.0"}
            ]
        }]
    }"#;
    SymbolFilters::from_exchange_info_json(sample, "BTCUSDT").map_err(|e| e.to_string())
}

fn run_replay(cfg: &AppConfig, args: &CliArgs, logger: &AsyncLogger) -> Result<(), String> {
    let replay_path = args
        .replay_path
        .as_ref()
        .ok_or_else(|| "missing replay path".to_string())?;
    let raw =
        fs::read_to_string(replay_path).map_err(|e| format!("failed to read replay file: {e}"))?;
    let fixture: ReplayFixture =
        serde_json::from_str(&raw).map_err(|e| format!("invalid replay JSON: {e}"))?;

    let mut suite = ModelSuite::load_active(&args.models_dir).map_err(|e| e.to_string())?;
    let mut feat_engine = FeatureEngine::from_strategies_config(&cfg.strategies);
    let mut risk = RiskManager::new(cfg.risk.clone());
    let filters = default_btcusdt_filters()?;
    let adapter = BinanceUsdmAdapter::new("wss://fstream.binance.com");
    let mut ring = RingBuffer::<BarInput>::with_capacity(256);
    let mut lat = StageLatencies::default();

    let sample_ws_json = r#"{"stream":"btcusdt@aggTrade","data":{"e":"aggTrade","E":1700000000100,"s":"BTCUSDT","a":1,"p":"50000.1","q":"0.25","f":1,"l":1,"T":1700000000099,"m":false}}"#;
    let mut model_in = [0.0f32; 20];
    let mut baseline_signals = 0u64;
    let mut serialized_orders = 0u64;

    for (idx, row) in fixture.rows.iter().enumerate() {
        let t_total = Instant::now();

        let t0 = Instant::now();
        let _ = adapter.parse_message(sample_ws_json)?;
        ring.push(row.bar);
        lat.parse.record_ns(t0.elapsed().as_nanos() as u64);

        let t1 = Instant::now();
        let fv = feat_engine.update(&row.bar);
        fv.write_model_input_f32(&mut model_in);
        lat.features.record_ns(t1.elapsed().as_nanos() as u64);

        let t2 = Instant::now();
        let _p_trend = suite
            .trend
            .predict_proba(&model_in)
            .map_err(|e| e.to_string())?;
        let _p_rev = suite
            .reversal
            .predict_proba(&model_in)
            .map_err(|e| e.to_string())?;
        let p_reg = suite
            .regime
            .predict_proba(&model_in)
            .map_err(|e| e.to_string())?;
        lat.inference.record_ns(t2.elapsed().as_nanos() as u64);

        let t3 = Instant::now();
        let is_ext_vol = p_reg[0] >= p_reg[1] && p_reg[0] >= p_reg[2];
        if let Some(sig) = evaluate_baseline_signal(&row.bar, &fv, &cfg.strategies, "auto") {
            baseline_signals += 1;
            let ctx = PreTradeContext {
                book_synced: true,
                ws_connected: true,
                data_age_ms: 50,
                spread_bps: 0.2,
                is_extreme_volatility: is_ext_vol,
                extreme_volatility_blocks_entry: cfg
                    .strategies
                    .regime
                    .extreme_volatility_blocks_entry,
                equity_usd: 10_000.0,
                day_start_equity_usd: 10_000.0,
                current_ts_ms: row.bar.close_ts_ms,
                open_positions_count: 0,
                total_open_notional_usd: 0.0,
                symbol_max_notional_usd: 1_000.0,
                entry_price: row.bar.close,
                stop_distance_price: (fv.atr * 1.5).max(1.0),
            };
            if let Ok(qty) = risk.check_entry(&ctx) {
                let cid = format!("p6_{idx}");
                let req = OrderRequest {
                    request_id: "req-1",
                    client_order_id: &cid,
                    side: sig.side,
                    order_kind: sig.order_kind,
                    position_mode: cfg.assets.account.position_mode,
                    raw_price: row.bar.close,
                    raw_qty: qty,
                    timestamp_ms: row.bar.close_ts_ms,
                };
                if serialize_order_payload(&req, &filters).is_ok() {
                    serialized_orders += 1;
                }
            }
        }
        lat.risk_and_serialize
            .record_ns(t3.elapsed().as_nanos() as u64);
        lat.total.record_ns(t_total.elapsed().as_nanos() as u64);
    }

    let p = lat.parse.summary();
    let f = lat.features.summary();
    let inf = lat.inference.summary();
    let r = lat.risk_and_serialize.summary();
    let tot = lat.total.summary();
    logger.try_log(
        LogLevel::Info,
        "replay",
        &format!(
            "completed rows={} baseline_signals={} serialized={}",
            fixture.rows.len(),
            baseline_signals,
            serialized_orders
        ),
    );
    println!(
        "REPLAY OK | rows={} | baseline_signals={} | serialized_orders={} | dropped_logs={}",
        fixture.rows.len(),
        baseline_signals,
        serialized_orders,
        logger.dropped_count()
    );
    println!("LATENCY (us) | stage              | p50     | p95     | p99     | max");
    println!(
        "             | parse (<1000us)    | {:7.1} | {:7.1} | {:7.1} | {:7.1}",
        p.p50_us, p.p95_us, p.p99_us, p.max_us
    );
    println!(
        "             | features (<2000us) | {:7.1} | {:7.1} | {:7.1} | {:7.1}",
        f.p50_us, f.p95_us, f.p99_us, f.max_us
    );
    println!(
        "             | ort_x3 (<3000us)   | {:7.1} | {:7.1} | {:7.1} | {:7.1}",
        inf.p50_us, inf.p95_us, inf.p99_us, inf.max_us
    );
    println!(
        "             | risk+ser (<1000us) | {:7.1} | {:7.1} | {:7.1} | {:7.1}",
        r.p50_us, r.p95_us, r.p99_us, r.max_us
    );
    println!(
        "             | TOTAL (<7000us)    | {:7.1} | {:7.1} | {:7.1} | {:7.1}",
        tot.p50_us, tot.p95_us, tot.p99_us, tot.max_us
    );
    Ok(())
}

async fn run_live_paper(cfg: &AppConfig, duration_sec: u64) -> Result<(), String> {
    #[allow(deprecated)]
    let _ = rustls::crypto::ring::default_provider().install_default();
    let symbols: Vec<String> = cfg
        .assets
        .assets
        .iter()
        .filter(|a| a.enabled)
        .map(|a| a.symbol.clone())
        .collect();
    let adapter = BinanceUsdmAdapter::new("wss://fstream.binance.com");
    let mkt_url = adapter.market_ws_url(&symbols);
    let (mut ws, _) = connect_async(&mkt_url)
        .await
        .map_err(|e| format!("failed to connect {mkt_url}: {e}"))?;

    let mut parse_lat = scalper_engine::metrics::LatencyHistogram::new();
    let deadline = tokio::time::Instant::now() + std::time::Duration::from_secs(duration_sec);
    let mut parsed_count = 0u64;
    while tokio::time::Instant::now() < deadline {
        match tokio::time::timeout_at(deadline, ws.next()).await {
            Ok(Some(Ok(msg))) => {
                if let Ok(text) = msg.to_text() {
                    let t0 = Instant::now();
                    if matches!(adapter.parse_message(text), Ok(Some(_))) {
                        parsed_count += 1;
                    }
                    parse_lat.record_ns(t0.elapsed().as_nanos() as u64);
                }
            }
            _ => break,
        }
    }
    let s = parse_lat.summary();
    let _ = ws.close(None).await;
    println!(
        "LIVE PAPER OK | url={mkt_url} | parsed={parsed_count} | p50={:.1}us | p95={:.1}us | p99={:.1}us",
        s.p50_us, s.p95_us, s.p99_us
    );
    Ok(())
}

fn load_dotenv_map(path: &Path) -> HashMap<String, String> {
    let mut map = HashMap::new();
    if let Ok(iter) = dotenvy::from_path_iter(path) {
        for item in iter.flatten() {
            let trimmed = item.1.trim().to_string();
            if !trimmed.is_empty() {
                map.insert(item.0, trimmed);
            }
        }
    }
    map
}

fn resolve_setting(
    process_env: Option<String>,
    file_env: &HashMap<String, String>,
    key: &str,
) -> Option<String> {
    process_env
        .map(|v| v.trim().to_string())
        .filter(|v| !v.is_empty())
        .or_else(|| file_env.get(key).cloned())
}

async fn run_control_server(
    cfg: AppConfig,
    args: &CliArgs,
    mode: String,
    logger: &AsyncLogger,
) -> Result<(), String> {
    let env_path = args.config_dir.join(".env");
    let file_env = load_dotenv_map(&env_path);

    let token = resolve_setting(
        env::var("CONTROL_API_TOKEN").ok(),
        &file_env,
        "CONTROL_API_TOKEN",
    )
    .ok_or_else(|| {
        "CONTROL_API_TOKEN must be set (fail-closed) when running --serve".to_string()
    })?;
    let bind_host = resolve_setting(
        env::var("CONTROL_API_BIND").ok(),
        &file_env,
        "CONTROL_API_BIND",
    )
    .unwrap_or_else(|| "127.0.0.1".to_string());
    let bind_port = resolve_setting(
        env::var("CONTROL_API_PORT").ok(),
        &file_env,
        "CONTROL_API_PORT",
    )
    .unwrap_or_else(|| "8080".to_string());
    let addr = format!("{bind_host}:{bind_port}");

    let db_path = resolve_setting(env::var("SQLITE_DB_PATH").ok(), &file_env, "SQLITE_DB_PATH")
        .unwrap_or_else(|| "data/state.db".to_string());
    let _journal = scalper_engine::oms::journal::SqliteJournal::open(&db_path)
        .map_err(|e| format!("failed to initialize SQLite WAL at `{db_path}`: {e}"))?;

    let whitelist_raw = resolve_setting(
        env::var("TELEGRAM_ALLOWED_CHAT_IDS").ok(),
        &file_env,
        "TELEGRAM_ALLOWED_CHAT_IDS",
    )
    .unwrap_or_default();
    let whitelist = scalper_engine::control::telegram::parse_chat_id_whitelist(&whitelist_raw);

    let models = match ModelSuite::load_active(&args.models_dir) {
        Ok(m) => Some(m),
        Err(err) => {
            logger.try_log(
                LogLevel::Warn,
                "control",
                &format!("starting without preloaded ONNX models: {err}"),
            );
            None
        }
    };

    let state = scalper_engine::control::state::ControlState::new(
        token,
        whitelist,
        mode.clone(),
        cfg,
        args.config_dir.clone(),
        args.models_dir.clone(),
        models,
    );
    let app = scalper_engine::control::build_router(state);
    let listener = tokio::net::TcpListener::bind(&addr)
        .await
        .map_err(|e| format!("failed to bind Control Plane at {addr}: {e}"))?;

    logger.try_log(
        LogLevel::Info,
        "control",
        &format!("listening on http://{addr} (mode={mode})"),
    );
    println!("CONTROL PLANE READY | bind=http://{addr} | mode={mode} | sqlite_wal={db_path}");

    axum::serve(listener, app)
        .with_graceful_shutdown(async {
            let _ = tokio::signal::ctrl_c().await;
        })
        .await
        .map_err(|e| format!("control server error: {e}"))
}

fn main() -> ExitCode {
    let args = match parse_args(env::args().skip(1)) {
        Ok(a) => a,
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

    let cfg = match AppConfig::load_from_dir(&args.config_dir) {
        Ok(c) => c,
        Err(err) => {
            eprintln!("config validation failed: {err}");
            return ExitCode::FAILURE;
        }
    };

    if mode == "demo" {
        match scalper_engine::connectors::auth::ExchangeCredentials::load_demo_from_env(
            &args.config_dir,
        ) {
            Ok(creds) => {
                println!(
                    "DEMO MODE GUARD OK | rest={} | ws_stream={} | ws_api={} | signing={:?}",
                    creds.rest_base_url,
                    creds.ws_stream_base_url,
                    creds.ws_api_base_url,
                    creds.signing_kind,
                );
            }
            Err(err) => {
                eprintln!("demo mode blocked: {err}");
                return ExitCode::FAILURE;
            }
        }
    }

    // Declare `_guard` before `logger` so LIFO drop closes `logger.tx` before joining the writer.
    let (_guard, logger) = {
        let (l, g) = AsyncLogger::init(cfg.logging.level, cfg.logging.async_buffer_size);
        (g, l)
    };

    if args.serve {
        let rt = match tokio::runtime::Runtime::new() {
            Ok(r) => r,
            Err(e) => {
                eprintln!("tokio runtime error: {e}");
                return ExitCode::FAILURE;
            }
        };
        return match rt.block_on(run_control_server(cfg, &args, mode, &logger)) {
            Ok(()) => ExitCode::SUCCESS,
            Err(e) => {
                eprintln!("control server failed: {e}");
                ExitCode::FAILURE
            }
        };
    }

    if args.replay_path.is_some() {
        return match run_replay(&cfg, &args, &logger) {
            Ok(()) => ExitCode::SUCCESS,
            Err(e) => {
                eprintln!("replay failed: {e}");
                ExitCode::FAILURE
            }
        };
    }

    if args.live_paper {
        let rt = match tokio::runtime::Runtime::new() {
            Ok(r) => r,
            Err(e) => {
                eprintln!("tokio runtime error: {e}");
                return ExitCode::FAILURE;
            }
        };
        return match rt.block_on(run_live_paper(&cfg, args.live_duration_sec)) {
            Ok(()) => ExitCode::SUCCESS,
            Err(e) => {
                eprintln!("live-paper failed: {e}");
                ExitCode::FAILURE
            }
        };
    }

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

#[cfg(test)]
mod tests {
    use super::{load_dotenv_map, resolve_setting};
    use std::collections::HashMap;
    use std::fs;
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn empty_process_env_falls_back_to_dotenv_file() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let tmp_path = std::env::temp_dir().join(format!("scalper_env_test_{nanos}.env"));
        let write_res = fs::write(
            &tmp_path,
            "# comment\nCONTROL_API_TOKEN=token-from-dotenv-file\nEMPTY_KEY=\n",
        );
        assert!(write_res.is_ok());

        let file_env = load_dotenv_map(&tmp_path);
        let _ = fs::remove_file(&tmp_path);

        assert_eq!(
            resolve_setting(Some(String::new()), &file_env, "CONTROL_API_TOKEN").as_deref(),
            Some("token-from-dotenv-file")
        );
        assert_eq!(
            resolve_setting(Some("   ".to_string()), &file_env, "CONTROL_API_TOKEN").as_deref(),
            Some("token-from-dotenv-file")
        );
        assert_eq!(
            resolve_setting(
                Some("override-from-shell".to_string()),
                &file_env,
                "CONTROL_API_TOKEN"
            )
            .as_deref(),
            Some("override-from-shell")
        );
        assert_eq!(
            resolve_setting(Some(String::new()), &file_env, "EMPTY_KEY"),
            None
        );
        assert_eq!(
            resolve_setting(None, &HashMap::new(), "CONTROL_API_TOKEN"),
            None
        );
    }
}
