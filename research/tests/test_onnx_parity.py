"""Unit test proving exported ONNX output matches LightGBM within 1e-5."""

import json
from pathlib import Path

import numpy as np
import pytest

lgb = pytest.importorskip("lightgbm")
ort = pytest.importorskip("onnxruntime")
pytest.importorskip("onnxmltools")

from scalper_research.export.onnx_export import (  # noqa: E402
    ONNX_PARITY_TOLERANCE,
    export_lightgbm_to_onnx,
    run_onnx_proba,
)
from scalper_research.training.labels import DIRECTION_CLASSES, MODEL_FEATURE_NAMES  # noqa: E402
from scalper_research.training.trainer import fit_lgbm_multiclass  # noqa: E402


def test_onnx_export_matches_lightgbm_within_1e5_and_writes_meta(tmp_path: Path) -> None:
    rng = np.random.default_rng(99)
    n_features = len(MODEL_FEATURE_NAMES)
    x = rng.normal(0.0, 1.0, size=(600, n_features)).astype(np.float32)
    y = np.where(x[:, 0] > 0.5, 1, np.where(x[:, 0] < -0.5, 2, 0)).astype(np.int64)

    model = fit_lgbm_multiclass(x[:450], y[:450], x_val=x[450:], y_val=y[450:], n_estimators=40)
    onnx_path, meta_path, max_diff = export_lightgbm_to_onnx(
        model=model,
        model_name="trend_test",
        output_dir=tmp_path,
        x_verify=x[450:],
        feature_names=MODEL_FEATURE_NAMES,
        class_labels=DIRECTION_CLASSES,
        temperature=1.15,
        selected_threshold=0.70,
        training_data_range_utc="2026-09-01..2026-11-12",
        holdout_excluded_from_utc="2026-11-13T00:00:00+00:00",
    )

    assert onnx_path.exists()
    assert meta_path.exists()
    assert max_diff <= ONNX_PARITY_TOLERANCE

    # Re-run independently to verify saved ONNX artifact.
    lgb_p = np.asarray(model.predict_proba(x[450:]), dtype=np.float64)
    onnx_p = run_onnx_proba(onnx_path, x[450:])
    assert float(np.max(np.abs(lgb_p - onnx_p))) <= ONNX_PARITY_TOLERANCE

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["feature_names"] == list(MODEL_FEATURE_NAMES)
    assert meta["feature_schema_version"] == "v1.0"
    assert meta["calibration"] == {"type": "temperature", "temperature": 1.15}
    assert meta["selected_threshold"] == 0.70
    assert len(meta["onnx_sha256"]) == 64
