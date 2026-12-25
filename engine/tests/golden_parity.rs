//! Golden parity test verifying Rust `FeatureEngine` and replay signals match Python
//! `IncrementalFeatureEngine` to within `1e-6` across all 32 features and 200 bars.

#![allow(clippy::unwrap_used, clippy::expect_used)]

use std::collections::HashMap;
use std::fs;
use std::path::Path;

use serde::Deserialize;

use scalper_engine::config::AppConfig;
use scalper_engine::features::{
    evaluate_baseline_signal, BarInput, FeatureEngine, SimpleSignal, FEATURE_NAMES,
};

#[derive(Deserialize)]
struct GoldenFixture {
    schema_version: String,
    feature_names: Vec<String>,
    rows: Vec<GoldenRow>,
}

#[derive(Deserialize)]
struct GoldenRow {
    bar: BarInput,
    features: HashMap<String, f64>,
    baseline_signal: Option<SimpleSignal>,
}

#[test]
fn rust_features_and_replay_signals_match_python_within_1e6() {
    let manifest_dir = Path::new(env!("CARGO_MANIFEST_DIR"));
    let cfg = AppConfig::load_from_dir(manifest_dir.join("..").join("config"))
        .expect("repo config must be valid");
    let raw = fs::read_to_string(manifest_dir.join("tests/fixtures/golden_features_v1.json"))
        .expect("golden fixture must exist");
    let fixture: GoldenFixture = serde_json::from_str(&raw).expect("valid fixture JSON");

    assert_eq!(fixture.schema_version, "v1.0");
    assert_eq!(
        fixture
            .feature_names
            .iter()
            .map(String::as_str)
            .collect::<Vec<_>>(),
        FEATURE_NAMES.to_vec()
    );

    let mut engine = FeatureEngine::from_strategies_config(&cfg.strategies);
    let mut max_abs_diff = 0.0f64;
    let mut worst_pair = String::new();
    let mut matched_signals = 0usize;

    for (t, row) in fixture.rows.iter().enumerate() {
        let fv = engine.update(&row.bar);
        for name in FEATURE_NAMES {
            let expected = row.features[name];
            let actual = fv.get_by_name(name).expect("feature must exist");
            let diff = (actual - expected).abs();
            if diff > max_abs_diff {
                max_abs_diff = diff;
                worst_pair = format!("t={t} feature={name} py={expected} rs={actual}");
            }
            assert!(
                diff <= 1e-6,
                "parity failure at t={t} feature={name}: py={expected:.12} rs={actual:.12} diff={diff:.3e}"
            );
        }

        let rs_sig = evaluate_baseline_signal(&row.bar, &fv, &cfg.strategies, "auto");
        assert_eq!(
            rs_sig, row.baseline_signal,
            "signal mismatch at t={t}: py={:?} rs={:?}",
            row.baseline_signal, rs_sig
        );
        if rs_sig.is_some() {
            matched_signals += 1;
        }
    }

    assert!(
        matched_signals > 0,
        "fixture should contain non-zero signals"
    );
    eprintln!(
        "GOLDEN PARITY OK | rows={} | signals={} | max_abs_diff={max_abs_diff:.3e} ({worst_pair})",
        fixture.rows.len(),
        matched_signals
    );
}
