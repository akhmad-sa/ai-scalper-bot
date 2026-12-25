//! Atomic hot reload for YAML configuration files and active ONNX models.
//!
//! Validation (including SHA-256 verification and dummy ONNX inference) completes
//! fully BEFORE acquiring the write lock. Any error leaves the existing live
//! configuration and models untouched without interrupting WebSocket state.

use std::path::Path;

use serde::Serialize;

use crate::config::AppConfig;
use crate::control::state::ControlState;
use crate::inference::ModelSuite;

#[derive(Debug, Clone, Serialize)]
pub struct ReloadResult {
    pub reloaded_config: bool,
    pub reloaded_models: bool,
    pub config_generation: u64,
    pub models_generation: u64,
    pub reload_count: u64,
}

fn verify_model_suite_dummy_inference(suite: &mut ModelSuite) -> Result<(), String> {
    let dummy = [0.0f32; 20];
    let _ = suite
        .trend
        .predict_proba(&dummy)
        .map_err(|e| format!("trend dummy inference failed: {e}"))?;
    let _ = suite
        .reversal
        .predict_proba(&dummy)
        .map_err(|e| format!("reversal dummy inference failed: {e}"))?;
    let _ = suite
        .regime
        .predict_proba(&dummy)
        .map_err(|e| format!("regime dummy inference failed: {e}"))?;
    Ok(())
}

/// Atomically validate and swap config and/or ONNX models.
pub async fn atomic_hot_reload(
    state: &ControlState,
    reload_config: bool,
    reload_models: bool,
    actor: &str,
) -> Result<ReloadResult, String> {
    let (config_dir, models_dir) = {
        let guard = state.inner.read().await;
        (guard.config_dir.clone(), guard.models_dir.clone())
    };

    // Validate completely outside the write lock.
    let new_cfg = if reload_config {
        Some(validate_config_dir(&config_dir)?)
    } else {
        None
    };

    let new_models = if reload_models {
        let mut suite = ModelSuite::load_active(&models_dir)
            .map_err(|e| format!("model reload failed: {e}"))?;
        verify_model_suite_dummy_inference(&mut suite)?;
        Some(suite)
    } else {
        None
    };

    // Commit swap atomically under write lock.
    let mut guard = state.inner.write().await;
    if let Some(cfg) = new_cfg {
        guard.default_log_level = cfg.logging.level;
        guard.config = cfg;
        guard.config_generation = guard.config_generation.saturating_add(1);
    }
    if let Some(suite) = new_models {
        guard.models = Some(suite);
        guard.models_generation = guard.models_generation.saturating_add(1);
    }
    guard.reload_count = guard.reload_count.saturating_add(1);
    let cfg_gen = guard.config_generation;
    let model_gen = guard.models_generation;
    let msg = format!("ok cfg_gen={cfg_gen} model_gen={model_gen}");
    guard.push_audit(actor, "reload", &msg);

    Ok(ReloadResult {
        reloaded_config: reload_config,
        reloaded_models: reload_models,
        config_generation: guard.config_generation,
        models_generation: guard.models_generation,
        reload_count: guard.reload_count,
    })
}

fn validate_config_dir(dir: &Path) -> Result<AppConfig, String> {
    AppConfig::load_from_dir(dir).map_err(|e| format!("config reload rejected: {e}"))
}
