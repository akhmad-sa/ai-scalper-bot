//! Non-blocking asynchronous JSON logger backed by a bounded channel.
//!
//! Hot-path callers invoke `try_log(...)` which never blocks on disk I/O and
//! increments `dropped_count()` if the background writer falls behind.

use std::io::Write;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::thread::{self, JoinHandle};
use std::time::{SystemTime, UNIX_EPOCH};

use tokio::sync::mpsc;

use crate::config::LogLevel;

/// Asynchronous logger handle safe to clone across tasks.
#[derive(Clone)]
pub struct AsyncLogger {
    tx: mpsc::Sender<String>,
    dropped: Arc<AtomicU64>,
    min_level: u8,
}

/// Guard owning the background writer thread for clean shutdown flushing.
pub struct LoggerGuard {
    tx: Option<mpsc::Sender<String>>,
    handle: Option<JoinHandle<()>>,
}

impl Drop for LoggerGuard {
    fn drop(&mut self) {
        // Avoid deadlocking if an `AsyncLogger` clone is dropped after this guard
        // (for example, `let (logger, _guard) = AsyncLogger::init(...)` drops `_guard` first).
        let can_join = self
            .tx
            .as_ref()
            .map(|t| t.strong_count() == 1)
            .unwrap_or(false);
        self.tx.take();
        if can_join {
            if let Some(handle) = self.handle.take() {
                let _ = handle.join();
            }
        }
    }
}

fn level_rank(level: LogLevel) -> u8 {
    match level {
        LogLevel::Trace => 0,
        LogLevel::Debug => 1,
        LogLevel::Info => 2,
        LogLevel::Warn => 3,
        LogLevel::Error => 4,
    }
}

fn level_str(level: LogLevel) -> &'static str {
    match level {
        LogLevel::Trace => "TRACE",
        LogLevel::Debug => "DEBUG",
        LogLevel::Info => "INFO",
        LogLevel::Warn => "WARN",
        LogLevel::Error => "ERROR",
    }
}

impl AsyncLogger {
    /// Spawn a background writer thread reading from a bounded channel.
    pub fn init(level: LogLevel, buffer_size: usize) -> (Self, LoggerGuard) {
        let cap = buffer_size.max(64);
        let (tx, mut rx) = mpsc::channel::<String>(cap);
        let dropped = Arc::new(AtomicU64::new(0));
        let tx_guard = tx.clone();

        let handle = thread::Builder::new()
            .name("scalper-async-log".to_string())
            .spawn(move || {
                while let Some(line) = rx.blocking_recv() {
                    // Lock stderr only per line so main-thread `eprintln!` never deadlocks.
                    let stderr = std::io::stderr();
                    let mut locked = stderr.lock();
                    let _ = writeln!(locked, "{line}");
                    let _ = locked.flush();
                }
            })
            .ok();

        let logger = Self {
            tx,
            dropped,
            min_level: level_rank(level),
        };
        let guard = LoggerGuard {
            tx: Some(tx_guard),
            handle,
        };
        (logger, guard)
    }

    /// Emit a structured JSON log line without blocking the calling task.
    pub fn try_log(&self, level: LogLevel, module: &str, message: &str) {
        if level_rank(level) < self.min_level {
            return;
        }
        let ts_ms = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_millis())
            .unwrap_or(0);
        let line = serde_json::json!({
            "ts_ms": ts_ms,
            "level": level_str(level),
            "module": module,
            "msg": message,
        })
        .to_string();
        if self.tx.try_send(line).is_err() {
            self.dropped.fetch_add(1, Ordering::Relaxed);
        }
    }

    pub fn dropped_count(&self) -> u64 {
        self.dropped.load(Ordering::Relaxed)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn drop_order_logger_before_or_after_guard_does_not_deadlock() {
        // Reproduces the exact tuple order that previously deadlocked on shutdown.
        let (logger, _guard) = AsyncLogger::init(LogLevel::Info, 64);
        logger.try_log(LogLevel::Info, "test", "hello");
        drop(_guard);
        drop(logger);

        // Normal order (guard outlives logger) flushes cleanly and never blocks stderr.
        let (_guard, logger) = {
            let (l, g) = AsyncLogger::init(LogLevel::Info, 64);
            (g, l)
        };
        logger.try_log(LogLevel::Info, "test", "world");
        eprintln!("stderr_not_blocked_ok");
        assert_eq!(logger.dropped_count(), 0);
    }
}
