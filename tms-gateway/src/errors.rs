use axum::http::{HeaderValue, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::Json;
use serde::{Deserialize, Serialize};

use crate::logging::scrub_sensitive;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum ErrorCategory {
    GatewayAuth,
    UpstreamAuth,
    Validation,
    RateLimited,
    StartupQuarantine,
    TransientRead,
    UpstreamConnectFailed,
    GatewayDraining,
    AmbiguousWrite,
}

impl ErrorCategory {
    pub fn as_metric_label(self) -> &'static str {
        match self {
            Self::GatewayAuth => "GATEWAY_AUTH",
            Self::UpstreamAuth => "UPSTREAM_AUTH",
            Self::Validation => "VALIDATION",
            Self::RateLimited => "RATE_LIMITED",
            Self::StartupQuarantine => "STARTUP_QUARANTINE",
            Self::TransientRead => "TRANSIENT_READ",
            Self::UpstreamConnectFailed => "UPSTREAM_CONNECT_FAILED",
            Self::GatewayDraining => "GATEWAY_DRAINING",
            Self::AmbiguousWrite => "AMBIGUOUS_WRITE",
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ErrorDetail {
    pub category: ErrorCategory,
    pub code: String,
    pub message: String,
    pub upstream_status: Option<u16>,
    pub pre_send: bool,
    pub retryable: bool,
    pub retry_after_seconds: Option<u64>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ErrorEnvelope {
    pub error: ErrorDetail,
}

#[derive(Debug, Clone)]
pub struct GatewayError {
    pub http_status: StatusCode,
    pub detail: ErrorDetail,
}

impl GatewayError {
    pub fn gateway_auth(message: impl Into<String>) -> Self {
        Self {
            http_status: StatusCode::UNAUTHORIZED,
            detail: ErrorDetail {
                category: ErrorCategory::GatewayAuth,
                code: "INVALID_GATEWAY_TOKEN".to_string(),
                message: scrub_sensitive(&message.into()),
                upstream_status: None,
                pre_send: true,
                retryable: false,
                retry_after_seconds: None,
            },
        }
    }

    pub fn upstream_auth(status: u16, message: impl Into<String>) -> Self {
        Self {
            http_status: StatusCode::from_u16(status).unwrap_or(StatusCode::UNAUTHORIZED),
            detail: ErrorDetail {
                category: ErrorCategory::UpstreamAuth,
                code: "UPSTREAM_AUTH_FAILED".to_string(),
                message: scrub_sensitive(&message.into()),
                upstream_status: Some(status),
                pre_send: false,
                retryable: false,
                retry_after_seconds: None,
            },
        }
    }

    pub fn validation(
        http_status: StatusCode,
        code: impl Into<String>,
        message: impl Into<String>,
        upstream_status: Option<u16>,
        pre_send: bool,
    ) -> Self {
        Self {
            http_status,
            detail: ErrorDetail {
                category: ErrorCategory::Validation,
                code: code.into(),
                message: scrub_sensitive(&message.into()),
                upstream_status,
                pre_send,
                retryable: false,
                retry_after_seconds: None,
            },
        }
    }

    pub fn rate_limited(retry_after_seconds: u64, upstream_status: Option<u16>) -> Self {
        let secs = retry_after_seconds.max(1);
        Self {
            http_status: StatusCode::TOO_MANY_REQUESTS,
            detail: ErrorDetail {
                category: ErrorCategory::RateLimited,
                code: "RATE_LIMITED".to_string(),
                message: format!("Upstream TMS rate limit active; retry after {secs}s"),
                upstream_status,
                pre_send: true,
                retryable: true,
                retry_after_seconds: Some(secs),
            },
        }
    }

    pub fn startup_quarantine(retry_after_seconds: u64) -> Self {
        let secs = retry_after_seconds.max(1);
        Self {
            http_status: StatusCode::SERVICE_UNAVAILABLE,
            detail: ErrorDetail {
                category: ErrorCategory::StartupQuarantine,
                code: "STARTUP_QUARANTINE".to_string(),
                message: format!("Gateway in startup rate-limit quarantine; retry after {secs}s"),
                upstream_status: None,
                pre_send: true,
                retryable: true,
                retry_after_seconds: Some(secs),
            },
        }
    }

    pub fn draining() -> Self {
        Self {
            http_status: StatusCode::SERVICE_UNAVAILABLE,
            detail: ErrorDetail {
                category: ErrorCategory::GatewayDraining,
                code: "GATEWAY_DRAINING".to_string(),
                message: "Gateway is shutting down; unstarted request aborted safely".to_string(),
                upstream_status: None,
                pre_send: true,
                retryable: true,
                retry_after_seconds: None,
            },
        }
    }

    pub fn upstream_connect_failed(is_timeout: bool, message: impl Into<String>) -> Self {
        Self {
            http_status: if is_timeout {
                StatusCode::GATEWAY_TIMEOUT
            } else {
                StatusCode::BAD_GATEWAY
            },
            detail: ErrorDetail {
                category: ErrorCategory::UpstreamConnectFailed,
                code: if is_timeout {
                    "UPSTREAM_CONNECT_TIMEOUT".to_string()
                } else {
                    "UPSTREAM_CONNECT_FAILED".to_string()
                },
                message: scrub_sensitive(&message.into()),
                upstream_status: None,
                pre_send: true,
                retryable: true,
                retry_after_seconds: None,
            },
        }
    }

    pub fn transient_read(
        code: impl Into<String>,
        message: impl Into<String>,
        upstream_status: Option<u16>,
        is_timeout: bool,
    ) -> Self {
        Self {
            http_status: if is_timeout {
                StatusCode::GATEWAY_TIMEOUT
            } else {
                StatusCode::BAD_GATEWAY
            },
            detail: ErrorDetail {
                category: ErrorCategory::TransientRead,
                code: code.into(),
                message: scrub_sensitive(&message.into()),
                upstream_status,
                pre_send: false,
                retryable: true,
                retry_after_seconds: None,
            },
        }
    }

    pub fn ambiguous_write(
        code: impl Into<String>,
        message: impl Into<String>,
        upstream_status: Option<u16>,
        is_timeout: bool,
    ) -> Self {
        Self {
            http_status: if is_timeout {
                StatusCode::GATEWAY_TIMEOUT
            } else {
                StatusCode::BAD_GATEWAY
            },
            detail: ErrorDetail {
                category: ErrorCategory::AmbiguousWrite,
                code: code.into(),
                message: scrub_sensitive(&message.into()),
                upstream_status,
                pre_send: false,
                retryable: false,
                retry_after_seconds: None,
            },
        }
    }

    pub fn envelope(&self) -> ErrorEnvelope {
        ErrorEnvelope {
            error: self.detail.clone(),
        }
    }
}

impl IntoResponse for GatewayError {
    fn into_response(self) -> Response {
        let retry_after = self.detail.retry_after_seconds;
        let status = self.http_status;
        let mut resp = (status, Json(self.envelope())).into_response();
        if let Some(secs) = retry_after {
            if let Ok(val) = HeaderValue::from_str(&secs.to_string()) {
                resp.headers_mut()
                    .insert(axum::http::header::RETRY_AFTER, val);
            }
        }
        resp
    }
}
