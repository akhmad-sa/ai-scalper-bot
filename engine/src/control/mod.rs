//! Local Control Plane HTTP API (DRP 6.1) secured with constant-time Bearer Token.
//!
//! Endpoints:
//! - `GET  /healthz`  (minimal liveness check for Docker healthcheck, no secrets)
//! - `POST /start`    (Bearer required)
//! - `POST /stop`     (Bearer required)
//! - `POST /kill`     (Bearer required — invokes kill hook & latches `killed=true`)
//! - `POST /reload`   (Bearer required — atomic YAML/ONNX hot reload)
//! - `GET  /status`   (Bearer required)
//! - `GET  /metrics`  (Bearer required — Prometheus text exposition format)
//! - `POST /debug`    (Bearer required — dynamic per-symbol log level + redacted dump)

pub mod reload;
pub mod state;
pub mod telegram;

use axum::extract::State;
use axum::http::{header, HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use serde::{Deserialize, Serialize};
use serde_json::json;
use subtle::ConstantTimeEq;

use crate::config::LogLevel;
use crate::control::reload::atomic_hot_reload;
use crate::control::state::{now_ms, ControlState};

/// Constant-time Bearer token check preventing timing side-channels.
fn is_authorized(headers: &HeaderMap, expected_token: &str) -> bool {
    if expected_token.is_empty() {
        return false;
    }
    let Some(val) = headers.get(header::AUTHORIZATION) else {
        return false;
    };
    let Ok(text) = val.to_str() else {
        return false;
    };
    let Some(provided) = text.strip_prefix("Bearer ") else {
        return false;
    };
    provided.len() == expected_token.len()
        && bool::from(provided.as_bytes().ct_eq(expected_token.as_bytes()))
}

fn unauthorized() -> Response {
    (
        StatusCode::UNAUTHORIZED,
        Json(json!({"error": "unauthorized: valid Bearer token required"})),
    )
        .into_response()
}

/// Build the Control Plane axum Router bound to `state`.
pub fn build_router(state: ControlState) -> Router {
    Router::new()
        .route("/healthz", get(healthz))
        .route("/start", post(handle_start))
        .route("/stop", post(handle_stop))
        .route("/kill", post(handle_kill))
        .route("/reload", post(handle_reload))
        .route("/status", get(handle_status))
        .route("/metrics", get(handle_metrics))
        .route("/debug", post(handle_debug))
        .with_state(state)
}

async fn healthz() -> impl IntoResponse {
    (StatusCode::OK, Json(json!({"status": "ok"})))
}

async fn handle_start(State(state): State<ControlState>, headers: HeaderMap) -> Response {
    if !is_authorized(&headers, &state.bearer_token) {
        return unauthorized();
    }
    let mut guard = state.inner.write().await;
    if guard.killed {
        guard.push_audit("api", "start", "rejected_killed");
        return (
            StatusCode::CONFLICT,
            Json(json!({"error": "engine is latched in killed state; restart container to reset"})),
        )
            .into_response();
    }
    guard.running = true;
    guard.last_heartbeat_ms = now_ms();
    guard.push_audit("api", "start", "ok");
    (
        StatusCode::OK,
        Json(json!({
            "running": true,
            "mode": guard.mode,
            "config_generation": guard.config_generation,
            "models_generation": guard.models_generation,
        })),
    )
        .into_response()
}

#[derive(Debug, Default, Deserialize)]
struct StopRequest {
    #[serde(default)]
    close_positions: bool,
}

async fn handle_stop(
    State(state): State<ControlState>,
    headers: HeaderMap,
    body: Option<Json<StopRequest>>,
) -> Response {
    if !is_authorized(&headers, &state.bearer_token) {
        return unauthorized();
    }
    let close_positions = body.map(|b| b.close_positions).unwrap_or(false);
    let mut guard = state.inner.write().await;
    guard.running = false;
    guard.last_heartbeat_ms = now_ms();
    let closed = if close_positions {
        if let Some(ref hook) = guard.kill_hook {
            match hook() {
                Ok(n) => n,
                Err(e) => {
                    guard.push_audit("api", "stop_close", &format!("error:{e}"));
                    return (StatusCode::INTERNAL_SERVER_ERROR, Json(json!({"error": e})))
                        .into_response();
                }
            }
        } else {
            0
        }
    } else {
        0
    };
    guard.push_audit("api", "stop", &format!("ok closed={closed}"));
    (
        StatusCode::OK,
        Json(json!({
            "running": false,
            "close_positions": close_positions,
            "positions_closed": closed,
        })),
    )
        .into_response()
}

async fn handle_kill(State(state): State<ControlState>, headers: HeaderMap) -> Response {
    if !is_authorized(&headers, &state.bearer_token) {
        return unauthorized();
    }
    let mut guard = state.inner.write().await;
    guard.running = false;
    guard.killed = true;
    guard.last_heartbeat_ms = now_ms();
    let closed = if let Some(ref hook) = guard.kill_hook {
        match hook() {
            Ok(n) => n,
            Err(e) => {
                guard.push_audit("api", "kill", &format!("error:{e}"));
                return (
                    StatusCode::INTERNAL_SERVER_ERROR,
                    Json(json!({"error": e, "killed": true})),
                )
                    .into_response();
            }
        }
    } else {
        0
    };
    guard.push_audit("api", "kill", &format!("ok closed={closed}"));
    (
        StatusCode::OK,
        Json(json!({
            "running": false,
            "killed": true,
            "positions_closed": closed,
        })),
    )
        .into_response()
}

#[derive(Debug, Deserialize)]
struct ReloadRequest {
    #[serde(default = "default_true")]
    reload_config: bool,
    #[serde(default)]
    reload_models: bool,
}

fn default_true() -> bool {
    true
}

impl Default for ReloadRequest {
    fn default() -> Self {
        Self {
            reload_config: true,
            reload_models: false,
        }
    }
}

async fn handle_reload(
    State(state): State<ControlState>,
    headers: HeaderMap,
    body: Option<Json<ReloadRequest>>,
) -> Response {
    if !is_authorized(&headers, &state.bearer_token) {
        return unauthorized();
    }
    let req = body.map(|b| b.0).unwrap_or_default();
    match atomic_hot_reload(&state, req.reload_config, req.reload_models, "api").await {
        Ok(res) => (StatusCode::OK, Json(json!(res))).into_response(),
        Err(err) => {
            let mut guard = state.inner.write().await;
            guard.push_audit("api", "reload", &format!("rejected:{err}"));
            (
                StatusCode::UNPROCESSABLE_ENTITY,
                Json(json!({"error": err, "kept_previous": true})),
            )
                .into_response()
        }
    }
}

#[derive(Serialize)]
struct AssetStatusView {
    symbol: String,
    enabled: bool,
    leverage: u32,
    max_notional_usd: f64,
    strategy_override: String,
}

async fn handle_status(State(state): State<ControlState>, headers: HeaderMap) -> Response {
    if !is_authorized(&headers, &state.bearer_token) {
        return unauthorized();
    }
    let mut guard = state.inner.write().await;
    guard.last_heartbeat_ms = now_ms();
    let assets: Vec<AssetStatusView> = guard
        .config
        .assets
        .assets
        .iter()
        .map(|a| AssetStatusView {
            symbol: a.symbol.clone(),
            enabled: a.enabled,
            leverage: a.leverage,
            max_notional_usd: a.max_notional_usd,
            strategy_override: format!("{:?}", a.strategy_override).to_ascii_lowercase(),
        })
        .collect();
    (
        StatusCode::OK,
        Json(json!({
            "mode": guard.mode,
            "running": guard.running,
            "killed": guard.killed,
            "started_at_ms": guard.started_at_ms,
            "heartbeat_ms": guard.last_heartbeat_ms,
            "position_mode": format!("{:?}", guard.config.assets.account.position_mode),
            "margin_mode": format!("{:?}", guard.config.assets.account.margin_mode),
            "bar_timeframe": format!("{:?}", guard.config.strategies.data.bar_timeframe),
            "config_generation": guard.config_generation,
            "models_generation": guard.models_generation,
            "reload_count": guard.reload_count,
            "assets": assets,
            "telemetry": guard.telemetry,
        })),
    )
        .into_response()
}

async fn handle_metrics(State(state): State<ControlState>, headers: HeaderMap) -> Response {
    if !is_authorized(&headers, &state.bearer_token) {
        return unauthorized();
    }
    let guard = state.inner.read().await;
    let t = &guard.telemetry;
    let body = format!(
        "# TYPE scalper_running gauge\nscalper_running {}\n\
         # TYPE scalper_killed gauge\nscalper_killed {}\n\
         # TYPE scalper_config_generation gauge\nscalper_config_generation {}\n\
         # TYPE scalper_models_generation gauge\nscalper_models_generation {}\n\
         # TYPE scalper_reload_count counter\nscalper_reload_count {}\n\
         # TYPE scalper_realized_pnl_usd gauge\nscalper_realized_pnl_usd {:.6}\n\
         # TYPE scalper_unrealized_pnl_usd gauge\nscalper_unrealized_pnl_usd {:.6}\n\
         # TYPE scalper_fill_ratio gauge\nscalper_fill_ratio {:.6}\n\
         # TYPE scalper_latency_p50_us gauge\nscalper_latency_p50_us {:.3}\n\
         # TYPE scalper_latency_p95_us gauge\nscalper_latency_p95_us {:.3}\n\
         # TYPE scalper_latency_p99_us gauge\nscalper_latency_p99_us {:.3}\n",
        u8::from(guard.running),
        u8::from(guard.killed),
        guard.config_generation,
        guard.models_generation,
        guard.reload_count,
        t.realized_pnl_usd,
        t.unrealized_pnl_usd,
        t.fill_ratio,
        t.total_latency.p50_us,
        t.total_latency.p95_us,
        t.total_latency.p99_us,
    );
    (
        StatusCode::OK,
        [(header::CONTENT_TYPE, "text/plain; version=0.0.4")],
        body,
    )
        .into_response()
}

#[derive(Debug, Default, Deserialize)]
struct DebugRequest {
    symbol: Option<String>,
    level: Option<String>,
}

fn parse_log_level(raw: &str) -> Option<LogLevel> {
    match raw.to_ascii_uppercase().as_str() {
        "TRACE" => Some(LogLevel::Trace),
        "DEBUG" => Some(LogLevel::Debug),
        "INFO" => Some(LogLevel::Info),
        "WARN" => Some(LogLevel::Warn),
        "ERROR" => Some(LogLevel::Error),
        _ => None,
    }
}

async fn handle_debug(
    State(state): State<ControlState>,
    headers: HeaderMap,
    body: Option<Json<DebugRequest>>,
) -> Response {
    if !is_authorized(&headers, &state.bearer_token) {
        return unauthorized();
    }
    let req = body.map(|b| b.0).unwrap_or_default();
    let mut guard = state.inner.write().await;

    if let (Some(sym), Some(lvl_raw)) = (req.symbol.as_deref(), req.level.as_deref()) {
        let Some(lvl) = parse_log_level(lvl_raw) else {
            return (
                StatusCode::BAD_REQUEST,
                Json(json!({"error": format!("invalid log level `{lvl_raw}`")})),
            )
                .into_response();
        };
        guard
            .symbol_log_levels
            .insert(sym.to_ascii_uppercase(), lvl);
        guard.push_audit(
            "api",
            "debug_level",
            &format!(
                "{}={}",
                sym.to_ascii_uppercase(),
                lvl_raw.to_ascii_uppercase()
            ),
        );
    }

    let levels: serde_json::Map<String, serde_json::Value> = guard
        .symbol_log_levels
        .iter()
        .map(|(k, v)| (k.clone(), json!(format!("{v:?}").to_ascii_uppercase())))
        .collect();
    let recent_audit: Vec<_> = guard.audit_log.iter().rev().take(10).cloned().collect();

    (
        StatusCode::OK,
        Json(json!({
            "default_log_level": format!("{:?}", guard.default_log_level).to_ascii_uppercase(),
            "symbol_log_levels": levels,
            "last_ai_scores": guard.last_ai_scores,
            "last_payload_preview": guard.last_payload_preview,
            "recent_audit": recent_audit,
        })),
    )
        .into_response()
}
