"""Export LightGBM classifiers to ONNX (zipmap=False) with parity verification and metadata."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import lightgbm as lgb
import numpy as np
import onnxruntime as ort
from onnxmltools import convert_lightgbm
from onnxmltools.convert.common.data_types import FloatTensorType

ONNX_PARITY_TOLERANCE = 1e-5
DEFAULT_OPSET = 15


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def run_onnx_proba(onnx_path: Path, x_float32: np.ndarray) -> np.ndarray:
    """Execute ONNX model and return float64 class probability matrix `[N, C]`."""
    sess = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
    input_name = sess.get_inputs()[0].name
    outputs = sess.run(None, {input_name: x_float32.astype(np.float32, copy=False)})
    # With zipmap=False, outputs[0] is predicted label and outputs[1] is probability tensor.
    proba = np.asarray(outputs[1], dtype=np.float64)
    return proba


def export_lightgbm_to_onnx(
    *,
    model: lgb.LGBMClassifier,
    model_name: str,
    output_dir: Path | str,
    x_verify: np.ndarray,
    feature_names: tuple[str, ...],
    class_labels: tuple[str, ...],
    temperature: float,
    selected_threshold: float,
    training_data_range_utc: str,
    holdout_excluded_from_utc: str,
    feature_schema_version: str = "v1.0",
    model_version: str = "1.0.0",
    training_proxy_mode: dict[str, bool] | None = None,
    val_metrics: dict[str, Any] | None = None,
    opset: int = DEFAULT_OPSET,
    parity_tol: float = ONNX_PARITY_TOLERANCE,
) -> tuple[Path, Path, float]:
    """Convert LightGBM classifier to ONNX, verify <= `parity_tol` diff, and write metadata JSON.

    Returns `(onnx_path, meta_path, max_abs_diff)`.
    """
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    onnx_path = out / f"{model_name}.onnx"
    meta_path = out / f"{model_name}.meta.json"

    n_features = len(feature_names)
    initial_types = [("float_input", FloatTensorType([None, n_features]))]
    onnx_model = convert_lightgbm(
        model,
        initial_types=initial_types,
        target_opset=opset,
        zipmap=False,
    )
    onnx_path.write_bytes(onnx_model.SerializeToString())

    # Compare LightGBM on float32 inputs so both engines evaluate identical IEEE-754 inputs.
    x_f32 = np.asarray(x_verify, dtype=np.float32)
    lgb_proba = np.asarray(model.predict_proba(x_f32), dtype=np.float64)
    onnx_proba = run_onnx_proba(onnx_path, x_f32)
    max_abs_diff = float(np.max(np.abs(lgb_proba - onnx_proba)))

    if max_abs_diff > parity_tol:
        onnx_path.unlink(missing_ok=True)
        raise ValueError(
            f"ONNX parity check failed for `{model_name}`: "
            f"max_abs_diff={max_abs_diff:.3e} > tol={parity_tol:.3e}"
        )

    metadata = {
        "model_name": model_name,
        "version": model_version,
        "created_at_utc": datetime.now(tz=UTC).isoformat(),
        "feature_schema_version": feature_schema_version,
        "feature_names": list(feature_names),
        "class_labels": list(class_labels),
        "scaler": {"type": "none"},
        "calibration": {
            "type": "temperature",
            "temperature": temperature,
        },
        "selected_threshold": selected_threshold,
        "training_data_range_utc": training_data_range_utc,
        "holdout_excluded_from_utc": holdout_excluded_from_utc,
        "training_proxy_mode": training_proxy_mode or {"is_l2_proxy": True, "is_oi_proxy": True},
        "onnx_file": onnx_path.name,
        "onnx_sha256": sha256_file(onnx_path),
        "onnx_opset": opset,
        "max_abs_diff_vs_lgbm": max_abs_diff,
        "parity_tolerance": parity_tol,
        "val_metrics": val_metrics or {},
    }
    meta_path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    return onnx_path, meta_path, max_abs_diff
