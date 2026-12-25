//! Integration tests for Control Plane API:
//! - Every endpoint (`/start`, `/stop`, `/kill`, `/reload`, `/status`, `/metrics`, `/debug`)
//! - Strict `401 Unauthorized` without or with wrong Bearer Token
//! - `/healthz` public liveness check
//! - Atomic hot reload rejecting invalid YAML while preserving the previous config
//! - Telegram `chat_id` whitelist enforcement

#![allow(clippy::unwrap_used, clippy::expect_used)]

use std::fs;
use std::path::Path;

use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpStream;

use scalper_engine::config::AppConfig;
use scalper_engine::control::build_router;
use scalper_engine::control::state::ControlState;
use scalper_engine::control::telegram::{handle_telegram_command, parse_chat_id_whitelist};

const TOKEN: &str = "test-control-token-super-secret-0123456789";

async fn spawn_server(config_dir: &Path, models_dir: &Path) -> (String, ControlState) {
    let cfg = AppConfig::load_from_dir(config_dir).expect("config must be valid");
    let state = ControlState::new(
        TOKEN.to_string(),
        parse_chat_id_whitelist("111222, 333444"),
        "paper".to_string(),
        cfg,
        config_dir.to_path_buf(),
        models_dir.to_path_buf(),
        None,
    );
    let router = build_router(state.clone());
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0")
        .await
        .expect("bind ephemeral port");
    let addr = listener.local_addr().expect("local addr").to_string();
    tokio::spawn(async move {
        let _ = axum::serve(listener, router).await;
    });
    (addr, state)
}

async fn http_req(
    addr: &str,
    method: &str,
    path: &str,
    auth: Option<&str>,
    body: Option<&str>,
) -> (u16, String) {
    let mut stream = TcpStream::connect(addr).await.expect("connect");
    let payload = body.unwrap_or("");
    let auth_header = auth
        .map(|t| format!("Authorization: {t}\r\n"))
        .unwrap_or_default();
    let req = format!(
        "{method} {path} HTTP/1.1\r\nHost: {addr}\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: {}\r\n{auth_header}\r\n{payload}",
        payload.len()
    );
    stream.write_all(req.as_bytes()).await.expect("write");
    let mut buf = Vec::new();
    stream.read_to_end(&mut buf).await.expect("read");
    let raw = String::from_utf8_lossy(&buf).to_string();
    let status_line = raw.lines().next().unwrap_or("");
    let code: u16 = status_line
        .split_whitespace()
        .nth(1)
        .and_then(|s| s.parse().ok())
        .unwrap_or(0);
    let body_part = raw.split("\r\n\r\n").nth(1).unwrap_or("").to_string();
    (code, body_part)
}

fn copy_repo_configs(dst: &Path) {
    let src = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("config");
    fs::create_dir_all(dst).expect("mkdir");
    for name in [
        "assets.yaml",
        "strategies.yaml",
        "risk.yaml",
        "logging.yaml",
    ] {
        fs::copy(src.join(name), dst.join(name)).expect("copy yaml");
    }
}

#[tokio::test]
async fn all_endpoints_require_bearer_and_enforce_atomic_reload() {
    let tmp_cfg = std::env::temp_dir().join("scalper_p8_control_cfg");
    let _ = fs::remove_dir_all(&tmp_cfg);
    copy_repo_configs(&tmp_cfg);
    let models_dir = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("models")
        .join("active");

    let (addr, state) = spawn_server(&tmp_cfg, &models_dir).await;
    let bearer = format!("Bearer {TOKEN}");

    // Public healthz succeeds.
    let (code, body) = http_req(&addr, "GET", "/healthz", None, None).await;
    assert_eq!(code, 200);
    assert!(body.contains("ok"));

    // EVERY protected endpoint must return 401 without token or with wrong token.
    for (method, path) in [
        ("POST", "/start"),
        ("POST", "/stop"),
        ("POST", "/kill"),
        ("POST", "/reload"),
        ("GET", "/status"),
        ("GET", "/metrics"),
        ("POST", "/debug"),
    ] {
        let (c_none, _) = http_req(&addr, method, path, None, None).await;
        assert_eq!(c_none, 401, "{method} {path} must reject missing token");
        let (c_bad, _) = http_req(&addr, method, path, Some("Bearer wrong-token"), None).await;
        assert_eq!(c_bad, 401, "{method} {path} must reject wrong token");
    }

    // Valid /start, /status, /metrics, /debug, /stop.
    let (c, b) = http_req(&addr, "POST", "/start", Some(&bearer), None).await;
    assert_eq!(c, 200);
    assert!(b.contains("\"running\":true"));

    let (c, b) = http_req(&addr, "GET", "/status", Some(&bearer), None).await;
    assert_eq!(c, 200);
    assert!(b.contains("\"mode\":\"paper\""));
    assert!(b.contains("BTCUSDT"));
    assert!(!b.contains(TOKEN));

    let (c, b) = http_req(&addr, "GET", "/metrics", Some(&bearer), None).await;
    assert_eq!(c, 200);
    assert!(b.contains("scalper_latency_p99_us"));
    assert!(b.contains("scalper_running 1"));

    let (c, b) = http_req(
        &addr,
        "POST",
        "/debug",
        Some(&bearer),
        Some(r#"{"symbol":"btcusdt","level":"DEBUG"}"#),
    )
    .await;
    assert_eq!(c, 200);
    assert!(b.contains("\"BTCUSDT\":\"DEBUG\""));

    // Atomic reload succeeds on valid config.
    let (c, b) = http_req(
        &addr,
        "POST",
        "/reload",
        Some(&bearer),
        Some(r#"{"reload_config":true,"reload_models":false}"#),
    )
    .await;
    assert_eq!(c, 200);
    assert!(b.contains("\"config_generation\":2"));

    // Corrupt logging.yaml -> reload MUST return 422 AND keep previous config_generation=2!
    fs::write(tmp_cfg.join("logging.yaml"), "invalid_key: true\n").expect("corrupt yaml");
    let (c, b) = http_req(
        &addr,
        "POST",
        "/reload",
        Some(&bearer),
        Some(r#"{"reload_config":true,"reload_models":false}"#),
    )
    .await;
    assert_eq!(c, 422);
    assert!(b.contains("\"kept_previous\":true"));
    let (c, b) = http_req(&addr, "GET", "/status", Some(&bearer), None).await;
    assert_eq!(c, 200);
    assert!(b.contains("\"config_generation\":2"));

    // Telegram whitelist rejects unknown chat_id and allows whitelisted chat_id.
    assert!(handle_telegram_command(&state, 999999, "/status")
        .await
        .is_err());
    assert!(handle_telegram_command(&state, 111222, "/status")
        .await
        .is_ok());

    // /stop and /kill (with hook verifying kill executed).
    state.set_kill_hook(|| Ok(2)).await;
    let (c, b) = http_req(
        &addr,
        "POST",
        "/stop",
        Some(&bearer),
        Some(r#"{"close_positions":false}"#),
    )
    .await;
    assert_eq!(c, 200);
    assert!(b.contains("\"running\":false"));

    let (c, b) = http_req(&addr, "POST", "/kill", Some(&bearer), None).await;
    assert_eq!(c, 200);
    assert!(b.contains("\"killed\":true"));
    assert!(b.contains("\"positions_closed\":2"));

    // Restart after /kill must be rejected (409).
    let (c, _) = http_req(&addr, "POST", "/start", Some(&bearer), None).await;
    assert_eq!(c, 409);

    let _ = fs::remove_dir_all(&tmp_cfg);
}
