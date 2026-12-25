//! Telegram control command dispatcher strictly guarded by `chat_id` whitelist.

use crate::control::reload::atomic_hot_reload;
use crate::control::state::{now_ms, ControlState};

/// Parse comma-separated `TELEGRAM_ALLOWED_CHAT_IDS` env value into integer IDs.
pub fn parse_chat_id_whitelist(raw: &str) -> Vec<i64> {
    raw.split(',')
        .filter_map(|part| part.trim().parse::<i64>().ok())
        .collect()
}

/// Dispatch a Telegram command if and only if `chat_id` is in the whitelist.
pub async fn handle_telegram_command(
    state: &ControlState,
    chat_id: i64,
    command: &str,
) -> Result<String, String> {
    let allowed = state.telegram_allowed_chat_ids.contains(&chat_id);
    if !allowed {
        let mut guard = state.inner.write().await;
        guard.push_audit(
            &format!("telegram:{chat_id}"),
            command.trim(),
            "denied_unauthorized_chat_id",
        );
        return Err(format!("unauthorized telegram chat_id {chat_id}"));
    }

    let actor = format!("telegram:{chat_id}");
    match command.split_whitespace().next().unwrap_or("") {
        "/status" => {
            let mut guard = state.inner.write().await;
            guard.last_heartbeat_ms = now_ms();
            guard.push_audit(&actor, "/status", "ok");
            Ok(format!(
                "mode={} running={} killed={} cfg_gen={} model_gen={} pnl={:.2}",
                guard.mode,
                guard.running,
                guard.killed,
                guard.config_generation,
                guard.models_generation,
                guard.telemetry.realized_pnl_usd + guard.telemetry.unrealized_pnl_usd
            ))
        }
        "/start" => {
            let mut guard = state.inner.write().await;
            if guard.killed {
                guard.push_audit(&actor, "/start", "rejected_killed");
                return Err("engine is in killed state".to_string());
            }
            guard.running = true;
            guard.push_audit(&actor, "/start", "ok");
            Ok("engine started".to_string())
        }
        "/stop" => {
            let mut guard = state.inner.write().await;
            guard.running = false;
            guard.push_audit(&actor, "/stop", "ok");
            Ok("engine gracefully stopped".to_string())
        }
        "/kill" => {
            let mut guard = state.inner.write().await;
            guard.running = false;
            guard.killed = true;
            let closed = if let Some(ref hook) = guard.kill_hook {
                hook()?
            } else {
                0
            };
            guard.push_audit(&actor, "/kill", &format!("ok closed={closed}"));
            Ok(format!("EMERGENCY KILL executed (closed={closed})"))
        }
        "/reload" => {
            let res = atomic_hot_reload(state, true, false, &actor).await?;
            Ok(format!(
                "reloaded cfg_gen={} model_gen={}",
                res.config_generation, res.models_generation
            ))
        }
        other => Err(format!("unknown telegram command `{other}`")),
    }
}
