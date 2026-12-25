//! Local ONNX Runtime (`ort`) inference loader with sidecar metadata validation
//! and temperature scaling matching Python P4 calibration.

use std::fs;
use std::path::{Path, PathBuf};

use ort::session::Session;
use ort::value::Tensor;
use serde::Deserialize;
use sha2::{Digest, Sha256};
use thiserror::Error;

use crate::features::MODEL_FEATURE_NAMES;

#[derive(Debug, Error)]
pub enum InferenceError {
    #[error("failed to read {path}: {source}")]
    Io {
        path: PathBuf,
        #[source]
        source: std::io::Error,
    },
    #[error("invalid model metadata JSON in {path}: {source}")]
    MetaJson {
        path: PathBuf,
        #[source]
        source: serde_json::Error,
    },
    #[error("model metadata mismatch for `{model}`: {message}")]
    Validation { model: String, message: String },
    #[error("ONNX runtime error: {0}")]
    Ort(String),
}

#[derive(Debug, Clone, Deserialize)]
pub struct CalibrationMeta {
    #[serde(rename = "type")]
    pub kind: String,
    pub temperature: f64,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ModelMetadata {
    pub model_name: String,
    pub version: String,
    pub feature_schema_version: String,
    pub feature_names: Vec<String>,
    pub class_labels: Vec<String>,
    pub calibration: CalibrationMeta,
    pub selected_threshold: f64,
    pub onnx_file: String,
    pub onnx_sha256: String,
}

/// Apply scalar temperature scaling identical to Python `apply_temperature_scaling`.
pub fn apply_temperature_scaling(raw: [f64; 3], temperature: f64) -> [f64; 3] {
    let t = if temperature > 0.0 && temperature.is_finite() {
        temperature
    } else {
        1.0
    };
    let mut logits = [0.0f64; 3];
    let mut max_logit = f64::NEG_INFINITY;
    for i in 0..3 {
        let clipped = raw[i].clamp(1e-12, 1.0);
        logits[i] = clipped.ln() / t;
        if logits[i] > max_logit {
            max_logit = logits[i];
        }
    }
    let mut exps = [0.0f64; 3];
    let mut sum = 0.0f64;
    for i in 0..3 {
        let e = (logits[i] - max_logit).exp();
        exps[i] = e;
        sum += e;
    }
    if sum <= 0.0 {
        return [1.0 / 3.0; 3];
    }
    [exps[0] / sum, exps[1] / sum, exps[2] / sum]
}

/// One loaded and integrity-verified ONNX model session.
pub struct OnnxModel {
    pub meta: ModelMetadata,
    session: Session,
}

impl OnnxModel {
    /// Load `<models_dir>/<name>.onnx` and validate its sidecar `<name>.meta.json`.
    pub fn load(models_dir: impl AsRef<Path>, name: &str) -> Result<Self, InferenceError> {
        let dir = models_dir.as_ref();
        let meta_path = dir.join(format!("{name}.meta.json"));
        let meta_raw = fs::read_to_string(&meta_path).map_err(|source| InferenceError::Io {
            path: meta_path.clone(),
            source,
        })?;
        let meta: ModelMetadata =
            serde_json::from_str(&meta_raw).map_err(|source| InferenceError::MetaJson {
                path: meta_path,
                source,
            })?;

        if meta.feature_schema_version != "v1.0" {
            return Err(InferenceError::Validation {
                model: name.to_string(),
                message: format!(
                    "expected feature_schema_version `v1.0`, got `{}`",
                    meta.feature_schema_version
                ),
            });
        }
        let expected_names: Vec<&str> = MODEL_FEATURE_NAMES.to_vec();
        let actual_names: Vec<&str> = meta.feature_names.iter().map(String::as_str).collect();
        if actual_names != expected_names {
            return Err(InferenceError::Validation {
                model: name.to_string(),
                message: "feature_names order or length does not match v1.0 schema".to_string(),
            });
        }
        if meta.class_labels.len() != 3 {
            return Err(InferenceError::Validation {
                model: name.to_string(),
                message: format!("expected 3 classes, got {}", meta.class_labels.len()),
            });
        }
        if !meta.calibration.temperature.is_finite() || meta.calibration.temperature <= 0.0 {
            return Err(InferenceError::Validation {
                model: name.to_string(),
                message: "calibration temperature must be finite and > 0".to_string(),
            });
        }

        let onnx_path = dir.join(&meta.onnx_file);
        let bytes = fs::read(&onnx_path).map_err(|source| InferenceError::Io {
            path: onnx_path.clone(),
            source,
        })?;
        let digest = hex::encode(Sha256::digest(&bytes));
        if digest != meta.onnx_sha256 {
            return Err(InferenceError::Validation {
                model: name.to_string(),
                message: format!(
                    "SHA-256 mismatch: expected `{}`, actual `{digest}`",
                    meta.onnx_sha256
                ),
            });
        }

        let session = Session::builder()
            .map_err(|e| InferenceError::Ort(e.to_string()))?
            .with_intra_threads(1)
            .map_err(|e| InferenceError::Ort(e.to_string()))?
            .commit_from_memory(&bytes)
            .map_err(|e| InferenceError::Ort(e.to_string()))?;

        Ok(Self { meta, session })
    }

    /// Run inference for a single 20-feature vector and return calibrated `[p0, p1, p2]`.
    pub fn predict_proba(&mut self, features: &[f32; 20]) -> Result<[f64; 3], InferenceError> {
        let tensor = Tensor::<f32>::from_array(([1usize, 20usize], features.to_vec()))
            .map_err(|e| InferenceError::Ort(e.to_string()))?;
        let outputs = self
            .session
            .run(ort::inputs![tensor])
            .map_err(|e| InferenceError::Ort(e.to_string()))?;
        let probs_value = outputs
            .get("probabilities")
            .or_else(|| outputs.get("output_probability"))
            .unwrap_or(&outputs[1]);
        let (_shape, data) = probs_value
            .try_extract_tensor::<f32>()
            .map_err(|e| InferenceError::Ort(e.to_string()))?;
        if data.len() < 3 {
            return Err(InferenceError::Ort(format!(
                "expected >= 3 output probabilities, got {}",
                data.len()
            )));
        }
        let raw = [data[0] as f64, data[1] as f64, data[2] as f64];
        Ok(apply_temperature_scaling(
            raw,
            self.meta.calibration.temperature,
        ))
    }
}

/// Container holding all three active models (`trend`, `reversal`, `regime`).
pub struct ModelSuite {
    pub trend: OnnxModel,
    pub reversal: OnnxModel,
    pub regime: OnnxModel,
}

impl ModelSuite {
    pub fn load_active(models_dir: impl AsRef<Path>) -> Result<Self, InferenceError> {
        let dir = models_dir.as_ref();
        Ok(Self {
            trend: OnnxModel::load(dir, "trend")?,
            reversal: OnnxModel::load(dir, "reversal")?,
            regime: OnnxModel::load(dir, "regime")?,
        })
    }
}
