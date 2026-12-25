//! Safe credential loading from `config/.env`, strict Demo/Testnet host allowlist,
//! and request signing supporting both `HMAC-SHA256` and `Ed25519` (`session.logon`).
//!
//! Secrets are never formatted in `Debug` output or error messages.

use std::collections::BTreeMap;
use std::env;
use std::fmt;
use std::path::Path;

use base64::engine::general_purpose::STANDARD as BASE64;
use base64::Engine;
use ring::hmac;
use ring::signature::Ed25519KeyPair;
use thiserror::Error;

const ALLOWED_REST_HOSTS: [&str; 2] = ["demo-fapi.binance.com", "testnet.binancefuture.com"];
const ALLOWED_WS_STREAM_HOSTS: [&str; 2] = ["demo-fstream.binance.com", "stream.binancefuture.com"];
const ALLOWED_WS_API_HOSTS: [&str; 2] = ["testnet.binancefuture.com", "demo-ws-fapi.binance.com"];

#[derive(Debug, Error, PartialEq, Eq)]
pub enum AuthError {
    #[error("refusing non-testnet/non-demo {kind} endpoint host (MVP safety guard)")]
    DisallowedHost { kind: &'static str },
    #[error("missing required environment variable `{0}` in config/.env")]
    MissingEnv(&'static str),
    #[error("invalid trading mode `{0}`: only `paper` and `demo` are allowed")]
    InvalidMode(String),
    #[error("invalid Ed25519 private key encoding")]
    InvalidEd25519Key,
}

/// Supported API key signing algorithms.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SigningKind {
    HmacSha256,
    Ed25519,
}

/// Non-leaking container for Binance Demo/Testnet endpoint URLs and credentials.
pub struct ExchangeCredentials {
    pub rest_base_url: String,
    pub ws_stream_base_url: String,
    pub ws_api_base_url: String,
    api_key: String,
    api_secret: String,
    pub signing_kind: SigningKind,
}

impl fmt::Debug for ExchangeCredentials {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("ExchangeCredentials")
            .field("rest_base_url", &self.rest_base_url)
            .field("ws_stream_base_url", &self.ws_stream_base_url)
            .field("ws_api_base_url", &self.ws_api_base_url)
            .field("api_key", &"[REDACTED]")
            .field("api_secret", &"[REDACTED]")
            .field("signing_kind", &self.signing_kind)
            .finish()
    }
}

fn extract_host(url: &str) -> Option<&str> {
    let after_scheme = url
        .strip_prefix("https://")
        .or_else(|| url.strip_prefix("wss://"))
        .or_else(|| url.strip_prefix("http://"))
        .or_else(|| url.strip_prefix("ws://"))?;
    let host_port = after_scheme.split('/').next()?;
    Some(host_port.split(':').next().unwrap_or(host_port))
}

/// Reject any URL whose host is not explicitly in the Demo/Testnet allowlist.
pub fn validate_testnet_urls(
    rest_url: &str,
    ws_stream_url: &str,
    ws_api_url: &str,
) -> Result<(), AuthError> {
    let rest_ok = extract_host(rest_url)
        .map(|h| ALLOWED_REST_HOSTS.iter().any(|a| h.eq_ignore_ascii_case(a)))
        .unwrap_or(false);
    if !rest_ok {
        return Err(AuthError::DisallowedHost { kind: "REST" });
    }

    let stream_ok = extract_host(ws_stream_url)
        .map(|h| {
            ALLOWED_WS_STREAM_HOSTS
                .iter()
                .any(|a| h.eq_ignore_ascii_case(a))
        })
        .unwrap_or(false);
    if !stream_ok {
        return Err(AuthError::DisallowedHost { kind: "WS stream" });
    }

    let api_ok = extract_host(ws_api_url)
        .map(|h| {
            ALLOWED_WS_API_HOSTS
                .iter()
                .any(|a| h.eq_ignore_ascii_case(a))
        })
        .unwrap_or(false);
    if !api_ok {
        return Err(AuthError::DisallowedHost { kind: "WS API" });
    }
    Ok(())
}

/// Build Binance canonical query string sorted alphabetically by key.
pub fn canonical_sorted_query(params: &BTreeMap<String, String>) -> String {
    params
        .iter()
        .filter(|(k, _)| k.as_str() != "signature")
        .map(|(k, v)| format!("{k}={v}"))
        .collect::<Vec<_>>()
        .join("&")
}

/// Compute lowercase hex HMAC-SHA256 signature over canonical sorted query string.
pub fn sign_hmac_sha256(secret: &str, payload: &str) -> String {
    let key = hmac::Key::new(hmac::HMAC_SHA256, secret.as_bytes());
    let tag = hmac::sign(&key, payload.as_bytes());
    hex::encode(tag.as_ref())
}

/// Compute base64 Ed25519 signature over canonical sorted query string using PKCS#8 DER bytes.
pub fn sign_ed25519_pkcs8(pkcs8_base64: &str, payload: &str) -> Result<String, AuthError> {
    let der = BASE64
        .decode(pkcs8_base64.trim())
        .map_err(|_| AuthError::InvalidEd25519Key)?;
    let kp = Ed25519KeyPair::from_pkcs8(&der).map_err(|_| AuthError::InvalidEd25519Key)?;
    let sig = kp.sign(payload.as_bytes());
    Ok(BASE64.encode(sig.as_ref()))
}

impl ExchangeCredentials {
    /// Load demo/testnet credentials from `config/.env` (if present) and process env.
    pub fn load_demo_from_env(config_dir: &Path) -> Result<Self, AuthError> {
        let env_path = config_dir.join(".env");
        if env_path.exists() {
            let _ = dotenvy::from_path(&env_path);
        }

        let rest_base_url = env::var("BINANCE_REST_BASE_URL")
            .unwrap_or_else(|_| "https://demo-fapi.binance.com".to_string());
        let ws_stream_base_url = env::var("BINANCE_WS_STREAM_BASE_URL")
            .unwrap_or_else(|_| "wss://demo-fstream.binance.com".to_string());
        let ws_api_base_url = env::var("BINANCE_WS_API_BASE_URL")
            .unwrap_or_else(|_| "wss://testnet.binancefuture.com/ws-fapi/v1".to_string());

        validate_testnet_urls(&rest_base_url, &ws_stream_base_url, &ws_api_base_url)?;

        let api_key = env::var("BINANCE_API_KEY")
            .ok()
            .filter(|v| !v.trim().is_empty())
            .ok_or(AuthError::MissingEnv("BINANCE_API_KEY"))?;
        let api_secret = env::var("BINANCE_API_SECRET")
            .ok()
            .filter(|v| !v.trim().is_empty())
            .ok_or(AuthError::MissingEnv("BINANCE_API_SECRET"))?;

        let signing_kind = match env::var("BINANCE_API_SIGNING")
            .unwrap_or_else(|_| "hmac".to_string())
            .to_ascii_lowercase()
            .as_str()
        {
            "ed25519" => SigningKind::Ed25519,
            _ => SigningKind::HmacSha256,
        };

        Ok(Self {
            rest_base_url: rest_base_url.trim_end_matches('/').to_string(),
            ws_stream_base_url: ws_stream_base_url.trim_end_matches('/').to_string(),
            ws_api_base_url: ws_api_base_url.trim_end_matches('/').to_string(),
            api_key,
            api_secret,
            signing_kind,
        })
    }

    /// Construct directly in unit tests without touching global env vars.
    pub fn for_testing(
        rest_base_url: &str,
        ws_stream_base_url: &str,
        ws_api_base_url: &str,
        api_key: &str,
        api_secret: &str,
        signing_kind: SigningKind,
    ) -> Result<Self, AuthError> {
        validate_testnet_urls(rest_base_url, ws_stream_base_url, ws_api_base_url)?;
        Ok(Self {
            rest_base_url: rest_base_url.trim_end_matches('/').to_string(),
            ws_stream_base_url: ws_stream_base_url.trim_end_matches('/').to_string(),
            ws_api_base_url: ws_api_base_url.trim_end_matches('/').to_string(),
            api_key: api_key.to_string(),
            api_secret: api_secret.to_string(),
            signing_kind,
        })
    }

    pub fn api_key(&self) -> &str {
        &self.api_key
    }

    pub fn sign_params(&self, params: &BTreeMap<String, String>) -> Result<String, AuthError> {
        let payload = canonical_sorted_query(params);
        match self.signing_kind {
            SigningKind::HmacSha256 => Ok(sign_hmac_sha256(&self.api_secret, &payload)),
            SigningKind::Ed25519 => sign_ed25519_pkcs8(&self.api_secret, &payload),
        }
    }
}
