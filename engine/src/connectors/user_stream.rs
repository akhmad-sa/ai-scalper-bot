//! Binance USD-M Futures User Data Stream (`/private/ws/<listenKey>`) parser.
//!
//! Handles `ORDER_TRADE_UPDATE`, `ALGO_UPDATE` (conditional stops since 2025-12-09),
//! and `ACCOUNT_UPDATE` events as verified in `docs/EXCHANGE_NOTES.md`.

/// Normalized private execution / account event pushed on `/private`.
#[derive(Debug, Clone, PartialEq)]
pub enum UserStreamEvent {
    OrderTradeUpdate {
        symbol: String,
        client_order_id: String,
        order_id: u64,
        side: String,
        status: String,
        last_filled_qty: f64,
        cumulative_filled_qty: f64,
        avg_price: f64,
        commission: f64,
        event_ts_ms: i64,
        reject_code: Option<i64>,
    },
    AlgoUpdate {
        symbol: String,
        client_algo_id: String,
        algo_id: u64,
        status: String,
        reject_reason: Option<String>,
        event_ts_ms: i64,
    },
    AccountUpdate {
        event_ts_ms: i64,
        positions: Vec<AccountPositionUpdate>,
    },
}

#[derive(Debug, Clone, PartialEq)]
pub struct AccountPositionUpdate {
    pub symbol: String,
    pub position_amt: f64,
    pub entry_price: f64,
    pub unrealized_pnl: f64,
    pub position_side: String,
}

/// Build mandatory routed `/private` WebSocket stream URL.
pub fn build_private_ws_url(ws_stream_base_url: &str, listen_key: &str) -> String {
    format!(
        "{}/private/ws/{}",
        ws_stream_base_url.trim_end_matches('/'),
        listen_key
    )
}

fn parse_str_f64(val: &serde_json::Value, key: &str) -> f64 {
    val.get(key)
        .and_then(|x| x.as_str())
        .and_then(|s| s.parse::<f64>().ok())
        .unwrap_or(0.0)
}

/// Parse one raw JSON frame received from `/private/ws/<listenKey>`.
pub fn parse_user_stream_event(raw_json: &str) -> Result<Option<UserStreamEvent>, String> {
    let v: serde_json::Value =
        serde_json::from_str(raw_json).map_err(|e| format!("user stream JSON error: {e}"))?;
    let Some(ev_type) = v.get("e").and_then(|x| x.as_str()) else {
        return Ok(None);
    };

    match ev_type {
        "ORDER_TRADE_UPDATE" => {
            let Some(o) = v.get("o") else {
                return Ok(None);
            };
            Ok(Some(UserStreamEvent::OrderTradeUpdate {
                symbol: o
                    .get("s")
                    .and_then(|x| x.as_str())
                    .unwrap_or_default()
                    .to_string(),
                client_order_id: o
                    .get("c")
                    .and_then(|x| x.as_str())
                    .unwrap_or_default()
                    .to_string(),
                order_id: o.get("i").and_then(|x| x.as_u64()).unwrap_or(0),
                side: o
                    .get("S")
                    .and_then(|x| x.as_str())
                    .unwrap_or_default()
                    .to_string(),
                status: o
                    .get("X")
                    .and_then(|x| x.as_str())
                    .unwrap_or_default()
                    .to_string(),
                last_filled_qty: parse_str_f64(o, "l"),
                cumulative_filled_qty: parse_str_f64(o, "z"),
                avg_price: parse_str_f64(o, "ap"),
                commission: parse_str_f64(o, "n"),
                event_ts_ms: v.get("E").and_then(|x| x.as_i64()).unwrap_or(0),
                reject_code: o.get("err").and_then(|x| x.as_i64()),
            }))
        }
        "ALGO_UPDATE" => {
            let Some(o) = v.get("o") else {
                return Ok(None);
            };
            Ok(Some(UserStreamEvent::AlgoUpdate {
                symbol: o
                    .get("s")
                    .and_then(|x| x.as_str())
                    .unwrap_or_default()
                    .to_string(),
                client_algo_id: o
                    .get("caid")
                    .or_else(|| o.get("c"))
                    .and_then(|x| x.as_str())
                    .unwrap_or_default()
                    .to_string(),
                algo_id: o
                    .get("aid")
                    .or_else(|| o.get("i"))
                    .and_then(|x| x.as_u64())
                    .unwrap_or(0),
                status: o
                    .get("X")
                    .or_else(|| o.get("algoStatus"))
                    .and_then(|x| x.as_str())
                    .unwrap_or_default()
                    .to_string(),
                reject_reason: o
                    .get("rm")
                    .or_else(|| o.get("reason"))
                    .and_then(|x| x.as_str())
                    .filter(|s| !s.is_empty())
                    .map(String::from),
                event_ts_ms: v.get("E").and_then(|x| x.as_i64()).unwrap_or(0),
            }))
        }
        "ACCOUNT_UPDATE" => {
            let mut positions = Vec::new();
            if let Some(arr) = v
                .get("a")
                .and_then(|a| a.get("P"))
                .and_then(|p| p.as_array())
            {
                for item in arr {
                    positions.push(AccountPositionUpdate {
                        symbol: item
                            .get("s")
                            .and_then(|x| x.as_str())
                            .unwrap_or_default()
                            .to_string(),
                        position_amt: parse_str_f64(item, "pa"),
                        entry_price: parse_str_f64(item, "ep"),
                        unrealized_pnl: parse_str_f64(item, "up"),
                        position_side: item
                            .get("ps")
                            .and_then(|x| x.as_str())
                            .unwrap_or("BOTH")
                            .to_string(),
                    });
                }
            }
            Ok(Some(UserStreamEvent::AccountUpdate {
                event_ts_ms: v.get("E").and_then(|x| x.as_i64()).unwrap_or(0),
                positions,
            }))
        }
        _ => Ok(None),
    }
}
