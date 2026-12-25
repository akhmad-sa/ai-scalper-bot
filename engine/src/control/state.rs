//! Shared runtime state for the Control Plane API and Telegram bot.

use std::collections::{HashMap, VecDeque};
use std::path::PathBuf;
use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

use serde::Serialize;
use tokio::sync::RwLock;

use crate::config::{AppConfig, LogLevel};
use crate::inference::ModelSuite;
use crate::metrics::LatencyPercentiles;
use crate::oms::executor::OrderExecutor;

/// Maximum number of audit log entries retained in memory for `/debug`.
const MAX_AUDIT_ENTRIES: usize = 200;

/// Current UTC Unix timestamp in milliseconds.
pub fn now_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as i64)
        .unwrap_or(0)
}

/// One redacted audit event recorded for control commands.
#[derive(Debug, Clone, Serialize)]
pub struct AuditEntry {
    pub ts_ms: i64,
    pub actor: String,
    pub action: String,
    pub outcome: String,
}

/// Snapshot of runtime performance and trading telemetry exposed via `/status` and `/metrics`.
#[derive(Debug, Clone, Serialize)]
pub struct TelemetrySnapshot {
    pub unrealized_pnl_usd: f64,
    pub realized_pnl_usd: f64,
    pub fills: u64,
    pub missed_fills: u64,
    pub fill_ratio: f64,
    pub circuit_breaker_active: bool,
    pub parse_latency: LatencyPercentiles,
    pub feature_latency: LatencyPercentiles,
    pub inference_latency: LatencyPercentiles,
    pub risk_serialize_latency: LatencyPercentiles,
    pub total_latency: LatencyPercentiles,
}

impl Default for TelemetrySnapshot {
    fn default() -> Self {
        let zero = LatencyPercentiles {
            count: 0,
            p50_us: 0.0,
            p95_us: 0.0,
            p99_us: 0.0,
            max_us: 0.0,
        };
        Self {
            unrealized_pnl_usd: 0.0,
            realized_pnl_usd: 0.0,
            fills: 0,
            missed_fills: 0,
            fill_ratio: 0.0,
            circuit_breaker_active: false,
            parse_latency: zero,
            feature_latency: zero,
            inference_latency: zero,
            risk_serialize_latency: zero,
            total_latency: zero,
        }
    }
}

/// Mutable inner state swapped atomically behind `Arc<RwLock<...>>`.
pub struct InnerState {
    pub mode: String,
    pub running: bool,
    pub killed: bool,
    pub started_at_ms: i64,
    pub last_heartbeat_ms: i64,
    pub config: AppConfig,
    pub config_dir: PathBuf,
    pub models_dir: PathBuf,
    pub models: Option<ModelSuite>,
    pub config_generation: u64,
    pub models_generation: u64,
    pub reload_count: u64,
    pub default_log_level: LogLevel,
    pub symbol_log_levels: HashMap<String, LogLevel>,
    pub last_ai_scores: HashMap<String, [f64; 3]>,
    pub last_payload_preview: Option<String>,
    pub telemetry: TelemetrySnapshot,
    pub audit_log: VecDeque<AuditEntry>,
    pub kill_hook: Option<Box<dyn Fn() -> Result<usize, String> + Send + Sync>>,
}

impl InnerState {
    pub fn push_audit(&mut self, actor: &str, action: &str, outcome: &str) {
        if self.audit_log.len() >= MAX_AUDIT_ENTRIES {
            self.audit_log.pop_front();
        }
        self.audit_log.push_back(AuditEntry {
            ts_ms: now_ms(),
            actor: actor.to_string(),
            action: action.to_string(),
            outcome: outcome.to_string(),
        });
    }
}

/// Cloneable application state shared across HTTP handlers and Telegram dispatcher.
#[derive(Clone)]
pub struct ControlState {
    pub bearer_token: String,
    pub telegram_allowed_chat_ids: Vec<i64>,
    pub inner: Arc<RwLock<InnerState>>,
}

impl ControlState {
    pub fn new(
        bearer_token: String,
        telegram_allowed_chat_ids: Vec<i64>,
        mode: String,
        config: AppConfig,
        config_dir: PathBuf,
        models_dir: PathBuf,
        models: Option<ModelSuite>,
    ) -> Self {
        let ts = now_ms();
        let default_log_level = config.logging.level;
        let has_models = models.is_some();
        let inner = InnerState {
            mode,
            running: false,
            killed: false,
            started_at_ms: ts,
            last_heartbeat_ms: ts,
            config,
            config_dir,
            models_dir,
            models,
            config_generation: 1,
            models_generation: u64::from(has_models),
            reload_count: 0,
            default_log_level,
            symbol_log_levels: HashMap::new(),
            last_ai_scores: HashMap::new(),
            last_payload_preview: None,
            telemetry: TelemetrySnapshot::default(),
            audit_log: VecDeque::with_capacity(MAX_AUDIT_ENTRIES),
            kill_hook: None,
        };
        Self {
            bearer_token,
            telegram_allowed_chat_ids,
            inner: Arc::new(RwLock::new(inner)),
        }
    }

    /// Attach a custom kill hook backed by an `OrderExecutor` (used in tests/demo runtime).
    pub async fn set_kill_hook<F>(&self, hook: F)
    where
        F: Fn() -> Result<usize, String> + Send + Sync + 'static,
    {
        let mut guard = self.inner.write().await;
        guard.kill_hook = Some(Box::new(hook));
    }

    /// Convenience helper building a kill hook from an executor wrapped in a `Mutex`.
    pub async fn attach_executor_kill_hook<E: OrderExecutor + Send + 'static>(
        &self,
        exec: std::sync::Arc<std::sync::Mutex<E>>,
    ) {
        self.set_kill_hook(move || {
            let mut ex = exec
                .lock()
                .map_err(|_| "executor mutex poisoned".to_string())?;
            let mut sm = crate::oms::state_machine::OrderStateMachine::new();
            let report = crate::oms::reconcile::execute_kill_all(&mut *ex, &mut sm);
            if !report.errors.is_empty() {
                return Err(report.errors.join("; "));
            }
            Ok(report.positions_closed)
        })
        .await;
    }
}
