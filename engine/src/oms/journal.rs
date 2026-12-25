//! Persistent SQLite WAL state journal for crash recovery (orders, algo stops, positions).

use std::path::Path;

use rusqlite::{params, Connection, Error as SqlError};
use thiserror::Error;

#[derive(Debug, Error)]
pub enum JournalError {
    #[error("SQLite error: {0}")]
    Sqlite(#[from] SqlError),
}

/// Stored open position snapshot for post-crash reconciliation.
#[derive(Debug, Clone, PartialEq)]
pub struct JournalPosition {
    pub symbol: String,
    pub qty: f64,
    pub entry_price: f64,
    pub stop_client_algo_id: Option<String>,
    pub stop_trigger_price: Option<f64>,
}

/// SQLite WAL journal storing live/demo OMS state outside the hot path.
pub struct SqliteJournal {
    conn: Connection,
}

/// Order record persisted in SQLite WAL for crash recovery.
#[derive(Debug, Clone, Copy)]
pub struct JournalOrder<'a> {
    pub client_order_id: &'a str,
    pub symbol: &'a str,
    pub side: &'a str,
    pub orig_qty: f64,
    pub filled_qty: f64,
    pub avg_price: f64,
    pub state: &'a str,
    pub updated_ts_ms: i64,
}

impl SqliteJournal {
    /// Open (or create) SQLite database at `path` and enable WAL mode.
    pub fn open(path: impl AsRef<Path>) -> Result<Self, JournalError> {
        let p = path.as_ref();
        if let Some(parent) = p.parent() {
            if !parent.as_os_str().is_empty() {
                let _ = std::fs::create_dir_all(parent);
            }
        }
        let conn = Connection::open(p)?;
        conn.execute_batch(
            "PRAGMA journal_mode=WAL;
             PRAGMA synchronous=NORMAL;
             CREATE TABLE IF NOT EXISTS orders (
                 client_order_id TEXT PRIMARY KEY,
                 symbol TEXT NOT NULL,
                 side TEXT NOT NULL,
                 orig_qty REAL NOT NULL,
                 filled_qty REAL NOT NULL,
                 avg_price REAL NOT NULL,
                 state TEXT NOT NULL,
                 updated_ts_ms INTEGER NOT NULL
             );
             CREATE TABLE IF NOT EXISTS positions (
                 symbol TEXT PRIMARY KEY,
                 qty REAL NOT NULL,
                 entry_price REAL NOT NULL,
                 stop_client_algo_id TEXT,
                 stop_trigger_price REAL,
                 updated_ts_ms INTEGER NOT NULL
             );",
        )?;
        Ok(Self { conn })
    }

    pub fn upsert_order(&self, ord: &JournalOrder<'_>) -> Result<(), JournalError> {
        self.conn.execute(
            "INSERT INTO orders (client_order_id, symbol, side, orig_qty, filled_qty, avg_price, state, updated_ts_ms)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8)
             ON CONFLICT(client_order_id) DO UPDATE SET
                 filled_qty=excluded.filled_qty,
                 avg_price=excluded.avg_price,
                 state=excluded.state,
                 updated_ts_ms=excluded.updated_ts_ms",
            params![
                ord.client_order_id,
                ord.symbol,
                ord.side,
                ord.orig_qty,
                ord.filled_qty,
                ord.avg_price,
                ord.state,
                ord.updated_ts_ms
            ],
        )?;
        Ok(())
    }

    pub fn upsert_position(
        &self,
        pos: &JournalPosition,
        updated_ts_ms: i64,
    ) -> Result<(), JournalError> {
        if pos.qty.abs() <= 1e-12 {
            self.conn.execute(
                "DELETE FROM positions WHERE symbol = ?1",
                params![pos.symbol],
            )?;
            return Ok(());
        }
        self.conn.execute(
            "INSERT INTO positions (symbol, qty, entry_price, stop_client_algo_id, stop_trigger_price, updated_ts_ms)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6)
             ON CONFLICT(symbol) DO UPDATE SET
                 qty=excluded.qty,
                 entry_price=excluded.entry_price,
                 stop_client_algo_id=excluded.stop_client_algo_id,
                 stop_trigger_price=excluded.stop_trigger_price,
                 updated_ts_ms=excluded.updated_ts_ms",
            params![
                pos.symbol,
                pos.qty,
                pos.entry_price,
                pos.stop_client_algo_id,
                pos.stop_trigger_price,
                updated_ts_ms
            ],
        )?;
        Ok(())
    }

    pub fn load_open_positions(&self) -> Result<Vec<JournalPosition>, JournalError> {
        let mut stmt = self.conn.prepare(
            "SELECT symbol, qty, entry_price, stop_client_algo_id, stop_trigger_price FROM positions",
        )?;
        let rows = stmt.query_map([], |r| {
            Ok(JournalPosition {
                symbol: r.get(0)?,
                qty: r.get(1)?,
                entry_price: r.get(2)?,
                stop_client_algo_id: r.get(3)?,
                stop_trigger_price: r.get(4)?,
            })
        })?;
        let mut out = Vec::new();
        for row in rows {
            out.push(row?);
        }
        Ok(out)
    }

    pub fn load_unknown_orders(&self) -> Result<Vec<(String, String)>, JournalError> {
        let mut stmt = self
            .conn
            .prepare("SELECT symbol, client_order_id FROM orders WHERE state = 'UNKNOWN'")?;
        let rows = stmt.query_map([], |r| Ok((r.get(0)?, r.get(1)?)))?;
        let mut out = Vec::new();
        for row in rows {
            out.push(row?);
        }
        Ok(out)
    }
}
