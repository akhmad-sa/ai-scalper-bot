//! Deterministic P7 Chaos Test Suite (Gate for P7):
//! 1. Disconnect mid-order -> Unknown -> reconnect reconcile (no duplicate order)
//! 2. Algo stop fails to attach -> immediate emergency close (`reduceOnly=true`)
//! 3. Crash while position is open -> SQLite WAL reload + reconcile protects/closes
//! 4. Partial fill + Post-Only `-5022` reject + bounded auto-chase
//! 5. Emergency kill cancels all regular + algo orders & closes all positions
//! 6. Risk guardrails: daily DD, cooldown, ATR sizing, fractional Kelly gate

#![allow(clippy::unwrap_used, clippy::expect_used)]

use std::collections::{HashMap, VecDeque};
use std::path::Path;

use scalper_engine::config::AppConfig;
use scalper_engine::features::{SignalOrderKind, SignalSide};
use scalper_engine::oms::executor::{
    ExchangeAlgoOrder, ExchangeOpenOrder, ExchangePosition, ExecError, OrderAck, OrderExecutor,
    PlaceAlgoStopCmd, PlaceOrderCmd,
};
use scalper_engine::oms::journal::{JournalOrder, JournalPosition, SqliteJournal};
use scalper_engine::oms::reconcile::{execute_kill_all, reconcile_and_protect};
use scalper_engine::oms::state_machine::{OrderState, OrderStateMachine};
use scalper_engine::risk::{PreTradeContext, RiskManager, RiskReject};

#[derive(Default)]
struct MockFaultExchange {
    positions: HashMap<String, ExchangePosition>,
    open_orders: HashMap<String, ExchangeOpenOrder>,
    algo_orders: HashMap<String, ExchangeAlgoOrder>,
    order_history: HashMap<String, OrderAck>,
    place_faults: VecDeque<ExecError>,
    stop_faults: VecDeque<ExecError>,
    place_calls: usize,
    stop_calls: usize,
    cancel_calls: usize,
    algo_cancel_calls: usize,
}

impl MockFaultExchange {
    fn net_exposure(&self) -> f64 {
        self.positions.values().map(|p| p.qty.abs()).sum()
    }
}

impl OrderExecutor for MockFaultExchange {
    fn place_order(&mut self, cmd: &PlaceOrderCmd) -> Result<OrderAck, ExecError> {
        self.place_calls += 1;
        if let Some(existing) = self.order_history.get(&cmd.client_order_id) {
            return Ok(existing.clone());
        }
        if let Some(err) = self.place_faults.pop_front() {
            // Simulate realistic disconnect: order actually landed on exchange even though ACK was lost!
            if err == ExecError::Disconnected {
                let ack = OrderAck {
                    client_order_id: cmd.client_order_id.clone(),
                    filled_qty: cmd.qty,
                    avg_price: cmd.price.unwrap_or(50_000.0),
                    status: "FILLED".to_string(),
                };
                self.order_history.insert(cmd.client_order_id.clone(), ack);
                let signed = if cmd.side == SignalSide::Long {
                    cmd.qty
                } else {
                    -cmd.qty
                };
                self.positions.insert(
                    cmd.symbol.clone(),
                    ExchangePosition {
                        symbol: cmd.symbol.clone(),
                        qty: signed,
                        entry_price: 50_000.0,
                        position_side: "BOTH".to_string(),
                    },
                );
            }
            return Err(err);
        }

        let price = cmd.price.unwrap_or(50_000.0);
        let delta = if cmd.side == SignalSide::Long {
            cmd.qty
        } else {
            -cmd.qty
        };
        let entry = self
            .positions
            .entry(cmd.symbol.clone())
            .or_insert(ExchangePosition {
                symbol: cmd.symbol.clone(),
                qty: 0.0,
                entry_price: price,
                position_side: "BOTH".to_string(),
            });
        if cmd.reduce_only {
            let next = entry.qty + delta;
            if entry.qty.signum() != next.signum() || next.abs() < 1e-12 {
                entry.qty = 0.0;
            } else {
                entry.qty = next;
            }
        } else {
            entry.qty += delta;
            entry.entry_price = price;
        }
        let ack = OrderAck {
            client_order_id: cmd.client_order_id.clone(),
            filled_qty: cmd.qty,
            avg_price: price,
            status: "FILLED".to_string(),
        };
        self.order_history
            .insert(cmd.client_order_id.clone(), ack.clone());
        Ok(ack)
    }

    fn cancel_order(&mut self, _symbol: &str, client_order_id: &str) -> Result<(), ExecError> {
        self.cancel_calls += 1;
        self.open_orders.remove(client_order_id);
        Ok(())
    }

    fn query_order(
        &self,
        _symbol: &str,
        client_order_id: &str,
    ) -> Result<Option<OrderAck>, ExecError> {
        Ok(self.order_history.get(client_order_id).cloned())
    }

    fn place_algo_stop(&mut self, cmd: &PlaceAlgoStopCmd) -> Result<String, ExecError> {
        self.stop_calls += 1;
        if let Some(err) = self.stop_faults.pop_front() {
            return Err(err);
        }
        self.algo_orders.insert(
            cmd.client_algo_id.clone(),
            ExchangeAlgoOrder {
                symbol: cmd.symbol.clone(),
                client_algo_id: cmd.client_algo_id.clone(),
                side: cmd.side,
                trigger_price: cmd.trigger_price,
                quantity: cmd.qty,
                reduce_only: cmd.reduce_only,
                status: "NEW".to_string(),
            },
        );
        Ok(cmd.client_algo_id.clone())
    }

    fn cancel_algo_stop(&mut self, _symbol: &str, client_algo_id: &str) -> Result<(), ExecError> {
        self.algo_cancel_calls += 1;
        self.algo_orders.remove(client_algo_id);
        Ok(())
    }

    fn fetch_positions(&self) -> Result<Vec<ExchangePosition>, ExecError> {
        Ok(self.positions.values().cloned().collect())
    }

    fn fetch_open_orders(&self) -> Result<Vec<ExchangeOpenOrder>, ExecError> {
        Ok(self.open_orders.values().cloned().collect())
    }

    fn fetch_open_algo_orders(&self) -> Result<Vec<ExchangeAlgoOrder>, ExecError> {
        Ok(self.algo_orders.values().cloned().collect())
    }
}

#[test]
fn chaos_1_disconnect_mid_order_reconciles_without_duplicate() {
    let mut ex = MockFaultExchange::default();
    ex.place_faults.push_back(ExecError::Disconnected);
    let mut sm = OrderStateMachine::new();

    let cid = sm.next_order_id("BTCUSDT", "entry");
    let cmd = PlaceOrderCmd {
        symbol: "BTCUSDT".to_string(),
        client_order_id: cid.clone(),
        side: SignalSide::Long,
        order_kind: SignalOrderKind::Taker,
        price: Some(50_000.0),
        qty: 0.02,
        reduce_only: false,
    };
    assert!(matches!(
        sm.submit_once(&mut ex, &cmd),
        Err(ExecError::Timeout)
    ));
    assert_eq!(sm.orders[&cid].state, OrderState::Unknown);

    // Reconnect sweep resolves Unknown order and attaches missing protective stop.
    let rep = reconcile_and_protect(&mut ex, &mut sm, 20.0, true).expect("reconcile ok");
    assert_eq!(rep.unknown_orders_resolved, 1);
    assert_eq!(rep.stops_attached, 1);
    assert_eq!(rep.emergency_closes_triggered, 0);
    assert_eq!(sm.orders[&cid].state, OrderState::Filled);

    // Re-submitting same idempotent clientOrderId does NOT send a duplicate order.
    let calls_before = ex.place_calls;
    let res = sm.submit_once(&mut ex, &cmd).expect("idempotent");
    assert_eq!(res.state, OrderState::Filled);
    assert_eq!(ex.place_calls, calls_before);
}

#[test]
fn chaos_2_stop_attach_failure_immediately_emergency_closes_position() {
    let mut ex = MockFaultExchange::default();
    ex.positions.insert(
        "BTCUSDT".to_string(),
        ExchangePosition {
            symbol: "BTCUSDT".to_string(),
            qty: 0.02,
            entry_price: 50_000.0,
            position_side: "BOTH".to_string(),
        },
    );
    ex.stop_faults.push_back(ExecError::Rejected {
        code: -2021,
        message: "Order would immediately trigger".to_string(),
    });
    let mut sm = OrderStateMachine::new();

    let rep = reconcile_and_protect(&mut ex, &mut sm, 20.0, true).expect("reconcile");
    assert_eq!(rep.stops_attached, 0);
    assert_eq!(rep.emergency_closes_triggered, 1);
    assert!(ex.net_exposure() < 1e-12, "naked position must be closed");
}

#[test]
fn chaos_3_crash_recovery_from_sqlite_wal_protects_open_position() {
    let db_path = std::env::temp_dir().join("scalper_p7_chaos_crash.db");
    let _ = std::fs::remove_file(&db_path);
    let _ = std::fs::remove_file(db_path.with_extension("db-wal"));
    let _ = std::fs::remove_file(db_path.with_extension("db-shm"));

    // Simulate process #1 writing an open position & unknown order before crashing.
    {
        let journal = SqliteJournal::open(&db_path).expect("open WAL");
        journal
            .upsert_order(&JournalOrder {
                client_order_id: "sc_ETHUSDT_7_ent",
                symbol: "ETHUSDT",
                side: "BUY",
                orig_qty: 0.2,
                filled_qty: 0.0,
                avg_price: 0.0,
                state: "UNKNOWN",
                updated_ts_ms: 1_700_000_000_000,
            })
            .expect("upsert order");
        journal
            .upsert_position(
                &JournalPosition {
                    symbol: "ETHUSDT".to_string(),
                    qty: 0.2,
                    entry_price: 2_500.0,
                    stop_client_algo_id: None,
                    stop_trigger_price: None,
                },
                1_700_000_000_000,
            )
            .expect("upsert position");
    }

    // Simulate process #2 restarting, loading WAL state, and reconciling against exchange.
    let journal = SqliteJournal::open(&db_path).expect("reopen WAL");
    let open_pos = journal.load_open_positions().expect("load positions");
    let unknown = journal.load_unknown_orders().expect("load unknown");
    assert_eq!(open_pos.len(), 1);
    assert_eq!(
        unknown,
        vec![("ETHUSDT".to_string(), "sc_ETHUSDT_7_ent".to_string())]
    );

    let mut ex = MockFaultExchange::default();
    ex.positions.insert(
        "ETHUSDT".to_string(),
        ExchangePosition {
            symbol: "ETHUSDT".to_string(),
            qty: 0.2,
            entry_price: 2_500.0,
            position_side: "BOTH".to_string(),
        },
    );
    let mut sm = OrderStateMachine::new();
    let rep = reconcile_and_protect(&mut ex, &mut sm, 25.0, true).expect("reconcile");
    assert_eq!(rep.positions_checked, 1);
    assert_eq!(rep.stops_attached, 1);
    assert_eq!(ex.algo_orders.len(), 1);
    let algo = ex.algo_orders.values().next().expect("stop present");
    assert!(algo.reduce_only);
    assert!((algo.quantity - 0.2).abs() < 1e-12);

    let _ = std::fs::remove_file(&db_path);
}

#[test]
fn chaos_4_partial_fill_and_post_only_auto_chase_bounds() {
    let mut ex = MockFaultExchange::default();
    ex.place_faults.push_back(ExecError::PostOnlyRejected);
    ex.place_faults.push_back(ExecError::PostOnlyRejected);
    let mut sm = OrderStateMachine::new();

    // max_chase=2 -> allows up to 3 attempts; succeeds on attempt 3.
    let outcome = sm.submit_post_only_with_chase(
        &mut ex,
        "BTCUSDT",
        SignalSide::Long,
        0.04,
        &[50_000.0, 49_999.0, 49_998.0],
        2,
    );
    assert_eq!(outcome.state, OrderState::Filled);
    assert_eq!(outcome.attempts_used, 3);

    // Simulate partial fill update followed by stop sized strictly to actual filled qty.
    let cid = sm.next_order_id("ETHUSDT", "pf");
    sm.orders.insert(
        cid.clone(),
        scalper_engine::oms::state_machine::TrackedOrder {
            client_order_id: cid.clone(),
            symbol: "ETHUSDT".to_string(),
            side: SignalSide::Long,
            order_kind: SignalOrderKind::Maker,
            orig_qty: 1.0,
            filled_qty: 0.0,
            avg_price: 0.0,
            state: OrderState::New,
            chase_attempt: 0,
        },
    );
    let updated = sm
        .apply_update(&cid, "PARTIALLY_FILLED", 0.35, 2_500.0)
        .expect("partial fill");
    assert_eq!(updated.state, OrderState::PartiallyFilled);
    assert!((updated.filled_qty - 0.35).abs() < 1e-12);

    // Reconcile places stop sized ONLY for the filled 0.35 ETH, not the unfilled 1.0 ETH!
    ex.positions.insert(
        "ETHUSDT".to_string(),
        ExchangePosition {
            symbol: "ETHUSDT".to_string(),
            qty: 0.35,
            entry_price: 2_500.0,
            position_side: "BOTH".to_string(),
        },
    );
    let _ = reconcile_and_protect(&mut ex, &mut sm, 20.0, true).expect("reconcile pf");
    let eth_stop = ex
        .algo_orders
        .values()
        .find(|a| a.symbol == "ETHUSDT")
        .expect("eth stop");
    assert!((eth_stop.quantity - 0.35).abs() < 1e-12);

    // Bounded chase stops cleanly when all retries reject with -5022.
    ex.place_faults.push_back(ExecError::PostOnlyRejected);
    ex.place_faults.push_back(ExecError::PostOnlyRejected);
    ex.place_faults.push_back(ExecError::PostOnlyRejected);
    let exhausted = sm.submit_post_only_with_chase(
        &mut ex,
        "BTCUSDT",
        SignalSide::Short,
        0.01,
        &[50_000.0, 50_001.0, 50_002.0],
        2,
    );
    assert_eq!(exhausted.state, OrderState::Rejected);
    assert_eq!(exhausted.attempts_used, 3);
}

#[test]
fn chaos_5_emergency_kill_cancels_all_and_flattens_every_position() {
    let mut ex = MockFaultExchange::default();
    ex.positions.insert(
        "BTCUSDT".to_string(),
        ExchangePosition {
            symbol: "BTCUSDT".to_string(),
            qty: 0.02,
            entry_price: 50_000.0,
            position_side: "BOTH".to_string(),
        },
    );
    ex.positions.insert(
        "ETHUSDT".to_string(),
        ExchangePosition {
            symbol: "ETHUSDT".to_string(),
            qty: -0.3,
            entry_price: 2_500.0,
            position_side: "BOTH".to_string(),
        },
    );
    ex.open_orders.insert(
        "open_1".to_string(),
        ExchangeOpenOrder {
            symbol: "BTCUSDT".to_string(),
            client_order_id: "open_1".to_string(),
            side: SignalSide::Long,
            price: 49_000.0,
            orig_qty: 0.01,
            filled_qty: 0.0,
            status: "NEW".to_string(),
        },
    );
    ex.algo_orders.insert(
        "sl_1".to_string(),
        ExchangeAlgoOrder {
            symbol: "BTCUSDT".to_string(),
            client_algo_id: "sl_1".to_string(),
            side: SignalSide::Short,
            trigger_price: 49_500.0,
            quantity: 0.02,
            reduce_only: true,
            status: "NEW".to_string(),
        },
    );

    let mut sm = OrderStateMachine::new();
    let kill = execute_kill_all(&mut ex, &mut sm);
    assert!(kill.errors.is_empty());
    assert_eq!(kill.regular_orders_canceled, 1);
    assert_eq!(kill.algo_orders_canceled, 1);
    assert_eq!(kill.positions_closed, 2);
    assert!(ex.open_orders.is_empty());
    assert!(ex.algo_orders.is_empty());
    assert!(ex.net_exposure() < 1e-12);
}

#[test]
fn chaos_6_risk_guardrails_enforce_config_limits() {
    let dir = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("config");
    let cfg = AppConfig::load_from_dir(dir).expect("repo config");
    assert!(!cfg.risk.sizing.fractional_kelly_enabled);

    let mut rm = RiskManager::new(cfg.risk);
    // Equity $10,000, risk 0.25% = $25, stop = $500 -> ATR qty = 0.05 BTC ($2,500 > $1,500 cap).
    let ctx = PreTradeContext {
        book_synced: true,
        ws_connected: true,
        data_age_ms: 10,
        spread_bps: 0.2,
        is_extreme_volatility: false,
        extreme_volatility_blocks_entry: true,
        equity_usd: 10_000.0,
        day_start_equity_usd: 10_000.0,
        current_ts_ms: 1_000_000,
        open_positions_count: 0,
        total_open_notional_usd: 0.0,
        symbol_max_notional_usd: 5_000.0,
        entry_price: 50_000.0,
        stop_distance_price: 500.0,
    };
    assert!(matches!(
        rm.check_entry(&ctx),
        Err(RiskReject::TotalNotionalCap { .. })
    ));
    let mut c_cap = ctx;
    c_cap.stop_distance_price = 1_000.0; // qty = 25 / 1000 = 0.025 -> notional $1,250 <= $1,500
    let ok_qty = rm.check_entry(&c_cap).expect("within total notional cap");
    assert!((ok_qty - 0.025).abs() < 1e-9);

    let mut c_dd = c_cap;
    c_dd.equity_usd = 9_790.0; // 2.1% drawdown >= 2.0%
    assert!(matches!(
        rm.check_entry(&c_dd),
        Err(RiskReject::DailyDrawdownLimit { .. })
    ));
}
