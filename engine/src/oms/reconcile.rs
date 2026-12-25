//! Startup & reconnect reconciliation, mandatory protective stop enforcement,
//! and emergency kill-all routine.

use crate::features::{SignalOrderKind, SignalSide};
use crate::oms::executor::{ExecError, OrderExecutor, PlaceAlgoStopCmd, PlaceOrderCmd};
use crate::oms::state_machine::OrderStateMachine;

/// Summary report returned after a reconciliation sweep.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct ReconcileReport {
    pub unknown_orders_resolved: usize,
    pub stops_attached: usize,
    pub emergency_closes_triggered: usize,
    pub positions_checked: usize,
}

/// Summary report returned after an emergency kill-all sweep.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct KillReport {
    pub regular_orders_canceled: usize,
    pub algo_orders_canceled: usize,
    pub positions_closed: usize,
    pub errors: Vec<String>,
}

/// Reconcile local state against exchange state.
///
/// Safety invariant:
/// Every open position MUST have an active `reduceOnly=true` algo stop covering
/// its quantity. If none exists, immediately attach one. If attaching the stop
/// fails, IMMEDIATELY emergency-close the position (`MARKET`/`IOC` `reduceOnly=true`).
pub fn reconcile_and_protect<E: OrderExecutor>(
    exec: &mut E,
    sm: &mut OrderStateMachine,
    default_stop_bps: f64,
    require_exchange_stop: bool,
) -> Result<ReconcileReport, ExecError> {
    let mut report = ReconcileReport::default();

    // 1) Resolve any Unknown orders before placing new ones (prevents duplicates).
    for (symbol, cid) in sm.unknown_order_ids() {
        if let Some(ack) = exec.query_order(&symbol, &cid)? {
            sm.apply_update(&cid, &ack.status, ack.filled_qty, ack.avg_price);
            report.unknown_orders_resolved += 1;
        }
    }

    // 2) Fetch authoritative exchange positions & active algo stops.
    let positions = exec.fetch_positions()?;
    let open_algos = exec.fetch_open_algo_orders()?;

    for pos in positions {
        if pos.qty.abs() <= 1e-12 {
            continue;
        }
        report.positions_checked += 1;
        if !require_exchange_stop {
            continue;
        }

        let pos_qty = pos.qty.abs();
        let close_side = if pos.qty > 0.0 {
            SignalSide::Short
        } else {
            SignalSide::Long
        };

        let covered_qty: f64 = open_algos
            .iter()
            .filter(|a| a.symbol == pos.symbol && a.reduce_only && a.side == close_side)
            .map(|a| a.quantity)
            .sum();

        if covered_qty + 1e-9 >= pos_qty {
            continue;
        }

        // Compute conservative protective stop trigger price.
        let dist = pos.entry_price * (default_stop_bps.max(5.0) / 10_000.0);
        let trig_price = if pos.qty > 0.0 {
            (pos.entry_price - dist).max(0.01)
        } else {
            pos.entry_price + dist
        };
        let algo_id = sm.next_algo_id(&pos.symbol);
        let stop_cmd = PlaceAlgoStopCmd {
            symbol: pos.symbol.clone(),
            client_algo_id: algo_id,
            side: close_side,
            trigger_price: trig_price,
            qty: pos_qty,
            reduce_only: true,
        };

        if exec.place_algo_stop(&stop_cmd).is_ok() {
            report.stops_attached += 1;
        } else {
            // Stop failed -> IMMEDIATELY close naked exposure with reduceOnly=true.
            let close_cid = sm.next_order_id(&pos.symbol, "emrg");
            let close_cmd = PlaceOrderCmd {
                symbol: pos.symbol.clone(),
                client_order_id: close_cid,
                side: close_side,
                order_kind: SignalOrderKind::Taker,
                price: None,
                qty: pos_qty,
                reduce_only: true,
            };
            exec.place_order(&close_cmd)?;
            report.emergency_closes_triggered += 1;
        }
    }

    Ok(report)
}

/// Cancel every open regular & algo order and close every open position (`reduceOnly=true`).
pub fn execute_kill_all<E: OrderExecutor>(exec: &mut E, sm: &mut OrderStateMachine) -> KillReport {
    let mut report = KillReport::default();

    match exec.fetch_open_orders() {
        Ok(open_orders) => {
            for ord in open_orders {
                match exec.cancel_order(&ord.symbol, &ord.client_order_id) {
                    Ok(()) => report.regular_orders_canceled += 1,
                    Err(e) => report.errors.push(format!(
                        "cancel {} {}: {e}",
                        ord.symbol, ord.client_order_id
                    )),
                }
            }
        }
        Err(e) => report.errors.push(format!("fetch_open_orders: {e}")),
    }

    match exec.fetch_open_algo_orders() {
        Ok(open_algos) => {
            for algo in open_algos {
                match exec.cancel_algo_stop(&algo.symbol, &algo.client_algo_id) {
                    Ok(()) => report.algo_orders_canceled += 1,
                    Err(e) => report.errors.push(format!(
                        "cancel_algo {} {}: {e}",
                        algo.symbol, algo.client_algo_id
                    )),
                }
            }
        }
        Err(e) => report.errors.push(format!("fetch_open_algo_orders: {e}")),
    }

    match exec.fetch_positions() {
        Ok(positions) => {
            for pos in positions {
                if pos.qty.abs() <= 1e-12 {
                    continue;
                }
                let close_side = if pos.qty > 0.0 {
                    SignalSide::Short
                } else {
                    SignalSide::Long
                };
                let cid = sm.next_order_id(&pos.symbol, "kill");
                let cmd = PlaceOrderCmd {
                    symbol: pos.symbol.clone(),
                    client_order_id: cid,
                    side: close_side,
                    order_kind: SignalOrderKind::Taker,
                    price: None,
                    qty: pos.qty.abs(),
                    reduce_only: true,
                };
                match exec.place_order(&cmd) {
                    Ok(_) => report.positions_closed += 1,
                    Err(e) => report
                        .errors
                        .push(format!("kill close {}: {e}", pos.symbol)),
                }
            }
        }
        Err(e) => report.errors.push(format!("fetch_positions: {e}")),
    }

    report
}
