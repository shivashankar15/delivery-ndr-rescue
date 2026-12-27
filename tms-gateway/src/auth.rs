use axum::extract::State;
use axum::http::{HeaderMap, Request, StatusCode};
use axum::middleware::Next;
use axum::response::Response;
use secrecy::{ExposeSecret, SecretString};
use sha2::{Digest, Sha256};
use subtle::ConstantTimeEq;

use crate::errors::GatewayError;
use crate::metrics::AuthScopeLabel;
use crate::AppState;

pub const GATEWAY_TOKEN_HEADER: &str = "x-gateway-token";
pub const TMS_API_KEY_HEADER: &str = "x-tms-api-key";

/// Compare a presented token against primary and optional next secret in constant time
/// using fixed-length SHA-256 digests so secret length cannot leak via short-circuiting.
pub fn verify_gateway_token(
    provided: &str,
    primary: &SecretString,
    next: Option<&SecretString>,
) -> bool {
    if provided.is_empty() {
        return false;
    }

    let provided_digest = sha256_bytes(provided.as_bytes());
    let primary_digest = sha256_bytes(primary.expose_secret().as_bytes());
    let mut matched = provided_digest.ct_eq(&primary_digest);

    if let Some(next_secret) = next {
        let next_digest = sha256_bytes(next_secret.expose_secret().as_bytes());
        matched |= provided_digest.ct_eq(&next_digest);
    }

    bool::from(matched)
}

fn sha256_bytes(input: &[u8]) -> [u8; 32] {
    let mut hasher = Sha256::new();
    hasher.update(input);
    hasher.finalize().into()
}

pub fn extract_tms_api_key(headers: &HeaderMap) -> Result<SecretString, GatewayError> {
    let val = headers
        .get(TMS_API_KEY_HEADER)
        .and_then(|v| v.to_str().ok())
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| {
            GatewayError::validation(
                StatusCode::BAD_REQUEST,
                "MISSING_TMS_API_KEY",
                "Missing or empty X-TMS-API-Key header",
                None,
                true,
            )
        })?;
    Ok(SecretString::new(val.to_string()))
}

pub async fn require_gateway_auth(
    State(state): State<AppState>,
    req: Request<axum::body::Body>,
    next: Next,
) -> Result<Response, GatewayError> {
    let provided = req
        .headers()
        .get(GATEWAY_TOKEN_HEADER)
        .and_then(|v| v.to_str().ok())
        .map(str::trim)
        .unwrap_or("");

    let ok = verify_gateway_token(
        provided,
        &state.settings.gateway_shared_secret,
        state.settings.gateway_shared_secret_next.as_ref(),
    );
    if !ok {
        state.metrics.record_auth_error(AuthScopeLabel::Gateway);
        tracing::warn!(
            auth_scope = "gateway",
            "Rejected internal gateway request with invalid or missing X-Gateway-Token"
        );
        return Err(GatewayError::gateway_auth(
            "Invalid or missing X-Gateway-Token",
        ));
    }

    Ok(next.run(req).await)
}
