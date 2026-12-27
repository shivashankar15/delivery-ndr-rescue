use chrono::Utc;
use rand::Rng;
use reqwest::{header::HeaderMap, Client, Method, StatusCode};
use secrecy::{ExposeSecret, SecretString};
use serde::de::DeserializeOwned;
use serde::Deserialize;
use std::sync::atomic::{AtomicU16, AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::sync::{Mutex, Notify};

use crate::config::Settings;
use crate::deadline::RequestDeadline;
use crate::errors::GatewayError;
use crate::logging::{hash_awb, hash_tenant_key};
use crate::metrics::{AuthScopeLabel, MetricsRegistry, RouteLabel};
use crate::models::{TmsNdrPage, TmsPincodeResult, TmsShipment};
use crate::rate_limit::{RateLimitBlock, RateLimiter, RequestPriority};

#[derive(Debug, Default)]
pub struct UpstreamTelemetry {
    consecutive_5xx: AtomicU64,
    last_status: AtomicU16,
    last_event_at: Mutex<Option<String>>,
    degraded: std::sync::atomic::AtomicBool,
}

impl UpstreamTelemetry {
    pub fn record_success(&self, status: u16) {
        self.consecutive_5xx.store(0, Ordering::Relaxed);
        self.last_status.store(status, Ordering::Relaxed);
        self.degraded.store(false, Ordering::Relaxed);
        if let Ok(mut guard) = self.last_event_at.try_lock() {
            *guard = Some(Utc::now().to_rfc3339());
        }
    }

    pub fn record_rate_limit(&self) {
        self.last_status.store(429, Ordering::Relaxed);
        if let Ok(mut guard) = self.last_event_at.try_lock() {
            *guard = Some(Utc::now().to_rfc3339());
        }
    }

    pub fn record_server_failure(&self, status: Option<u16>) {
        self.consecutive_5xx.fetch_add(1, Ordering::Relaxed);
        if let Some(code) = status {
            self.last_status.store(code, Ordering::Relaxed);
        }
        self.degraded.store(true, Ordering::Relaxed);
        if let Ok(mut guard) = self.last_event_at.try_lock() {
            *guard = Some(Utc::now().to_rfc3339());
        }
    }

    pub async fn snapshot(&self) -> (&'static str, u64, Option<u16>, Option<String>) {
        let last_status_raw = self.last_status.load(Ordering::Relaxed);
        let status_label = if last_status_raw == 0 && !self.degraded.load(Ordering::Relaxed) {
            "unknown"
        } else if self.degraded.load(Ordering::Relaxed) {
            "degraded"
        } else {
            "ok"
        };
        let last_event = self.last_event_at.lock().await.clone();
        (
            status_label,
            self.consecutive_5xx.load(Ordering::Relaxed),
            if last_status_raw == 0 {
                None
            } else {
                Some(last_status_raw)
            },
            last_event,
        )
    }
}

#[derive(Debug, Deserialize)]
struct UpstreamErrorBody {
    error: Option<UpstreamErrorDetail>,
}

#[derive(Debug, Deserialize)]
struct UpstreamErrorDetail {
    code: Option<String>,
    message: Option<String>,
}

pub struct TmsUpstreamClient {
    http: Client,
    base_url: String,
    log_hash_salt: SecretString,
    read_timeout: Duration,
    write_timeout: Duration,
    read_max_retries: u32,
    write_retry_on_429: bool,
    rate_limiter: Arc<dyn RateLimiter>,
    metrics: Arc<MetricsRegistry>,
    telemetry: Arc<UpstreamTelemetry>,
    shutdown_notify: Arc<Notify>,
}

impl TmsUpstreamClient {
    pub fn new(
        settings: &Settings,
        rate_limiter: Arc<dyn RateLimiter>,
        metrics: Arc<MetricsRegistry>,
        telemetry: Arc<UpstreamTelemetry>,
        shutdown_notify: Arc<Notify>,
    ) -> Result<Self, reqwest::Error> {
        let http = Client::builder()
            .connect_timeout(settings.tms_connect_timeout())
            .redirect(reqwest::redirect::Policy::none())
            .pool_idle_timeout(Duration::from_secs(60))
            .build()?;

        Ok(Self {
            http,
            base_url: settings.tms_base_url.clone(),
            log_hash_salt: settings.log_hash_salt.clone(),
            read_timeout: settings.tms_read_timeout(),
            write_timeout: settings.tms_write_timeout(),
            read_max_retries: settings.tms_read_max_retries,
            write_retry_on_429: settings.write_retry_on_429,
            rate_limiter,
            metrics,
            telemetry,
            shutdown_notify,
        })
    }

    pub async fn get_ndr(
        &self,
        api_key: &SecretString,
        query: &[(&str, &str)],
        awb_for_log: Option<&str>,
        priority: RequestPriority,
        deadline: &RequestDeadline,
        correlation_id: &str,
    ) -> Result<TmsNdrPage, GatewayError> {
        let query_pairs: Vec<(String, String)> = query
            .iter()
            .map(|(k, v)| ((*k).to_string(), (*v).to_string()))
            .collect();
        self.execute_json(
            Method::GET,
            "/v1/ndr",
            RouteLabel::Ndr,
            Some(&query_pairs),
            None,
            api_key,
            None,
            awb_for_log,
            priority,
            false,
            deadline,
            correlation_id,
        )
        .await
    }

    pub async fn get_shipment(
        &self,
        api_key: &SecretString,
        awb: &str,
        priority: RequestPriority,
        deadline: &RequestDeadline,
        correlation_id: &str,
    ) -> Result<TmsShipment, GatewayError> {
        let path = format!("/v1/shipments/{awb}");
        self.execute_json(
            Method::GET,
            &path,
            RouteLabel::ShipmentGet,
            None,
            None,
            api_key,
            None,
            Some(awb),
            priority,
            false,
            deadline,
            correlation_id,
        )
        .await
    }

    pub async fn check_pincode(
        &self,
        api_key: &SecretString,
        pincode: &str,
        priority: RequestPriority,
        deadline: &RequestDeadline,
        correlation_id: &str,
    ) -> Result<TmsPincodeResult, GatewayError> {
        let path = format!("/v1/pincodes/{pincode}");
        match self
            .execute_json::<TmsPincodeResult>(
                Method::GET,
                &path,
                RouteLabel::PincodeCheck,
                None,
                None,
                api_key,
                None,
                None,
                priority,
                false,
                deadline,
                correlation_id,
            )
            .await
        {
            Ok(res) => Ok(res),
            Err(err)
                if err.detail.upstream_status == Some(404)
                    && err.detail.category == crate::errors::ErrorCategory::Validation =>
            {
                Ok(TmsPincodeResult {
                    pincode: pincode.to_string(),
                    valid: false,
                    serviceable: false,
                })
            }
            Err(err) => Err(err),
        }
    }

    #[allow(clippy::too_many_arguments)]
    pub async fn post_write(
        &self,
        path: &str,
        route_label: RouteLabel,
        body: serde_json::Value,
        api_key: &SecretString,
        idempotency_key: &str,
        awb: &str,
        priority: RequestPriority,
        deadline: &RequestDeadline,
        correlation_id: &str,
    ) -> Result<TmsShipment, GatewayError> {
        self.execute_json(
            Method::POST,
            path,
            route_label,
            None,
            Some(body),
            api_key,
            Some(idempotency_key),
            Some(awb),
            priority,
            true,
            deadline,
            correlation_id,
        )
        .await
    }

    #[allow(clippy::too_many_arguments)]
    async fn execute_json<T: DeserializeOwned>(
        &self,
        method: Method,
        path: &str,
        route_label: RouteLabel,
        query: Option<&[(String, String)]>,
        body: Option<serde_json::Value>,
        api_key: &SecretString,
        idempotency_key: Option<&str>,
        awb_for_log: Option<&str>,
        priority: RequestPriority,
        is_write: bool,
        deadline: &RequestDeadline,
        correlation_id: &str,
    ) -> Result<T, GatewayError> {
        let tenant_hash = hash_tenant_key(api_key.expose_secret());
        let awb_hash = awb_for_log
            .map(|a| hash_awb(self.log_hash_salt.expose_secret(), a))
            .unwrap_or_else(|| "none".to_string());

        let max_attempts = if is_write {
            // Writes NEVER retry on 5xx or post-send timeout; optional 1 retry only on pre-mutation 429 if enabled.
            if self.write_retry_on_429 {
                2
            } else {
                1
            }
        } else {
            1 + self.read_max_retries
        };

        let per_attempt_cap = if is_write {
            self.write_timeout
        } else {
            self.read_timeout
        };

        let url = format!("{}{}", self.base_url, path);

        for attempt in 1..=max_attempts {
            if deadline.is_expired() {
                return Err(if is_write {
                    self.metrics.record_ambiguous_write(route_label);
                    GatewayError::ambiguous_write(
                        "WRITE_DEADLINE_EXCEEDED",
                        "Write request exceeded bounded gateway deadline before completion",
                        None,
                        true,
                    )
                } else {
                    GatewayError::transient_read(
                        "READ_DEADLINE_EXCEEDED",
                        "Read request exceeded bounded gateway deadline",
                        None,
                        true,
                    )
                });
            }

            let waited = match self
                .rate_limiter
                .acquire(&tenant_hash, priority, deadline, &self.shutdown_notify)
                .await
            {
                Ok(w) => w,
                Err(RateLimitBlock::Draining) => return Err(GatewayError::draining()),
                Err(RateLimitBlock::StartupQuarantine { retry_after }) => {
                    return Err(GatewayError::startup_quarantine(
                        ceil_seconds(retry_after).max(1),
                    ));
                }
                Err(RateLimitBlock::Cooldown { retry_after }) => {
                    self.metrics.record_rate_limited_429(route_label);
                    return Err(GatewayError::rate_limited(
                        ceil_seconds(retry_after).max(1),
                        None,
                    ));
                }
            };
            self.metrics
                .record_rate_limit_wait(priority.as_metric_label(), waited);

            let Some(attempt_timeout) = deadline.bounded_attempt_timeout(per_attempt_cap) else {
                return Err(if is_write {
                    self.metrics.record_ambiguous_write(route_label);
                    GatewayError::ambiguous_write(
                        "WRITE_DEADLINE_EXCEEDED",
                        "Write request ran out of time before sending upstream attempt",
                        None,
                        true,
                    )
                } else {
                    GatewayError::transient_read(
                        "READ_DEADLINE_EXCEEDED",
                        "Read request ran out of time before upstream attempt",
                        None,
                        true,
                    )
                });
            };

            let mut req = self
                .http
                .request(method.clone(), &url)
                .bearer_auth(api_key.expose_secret())
                .timeout(attempt_timeout);

            if let Some(q) = query {
                req = req.query(q);
            }
            if let Some(idem) = idempotency_key {
                // Never generate or modify caller-supplied Idempotency-Key values.
                req = req.header("Idempotency-Key", idem);
            }
            if let Some(ref payload) = body {
                req = req.json(payload);
            }

            let attempt_started = Instant::now();
            let send_res = req.send().await;
            let attempt_elapsed = attempt_started.elapsed();

            let resp = match send_res {
                Ok(r) => r,
                Err(err) => {
                    let is_connect = err.is_connect();
                    let is_timeout = err.is_timeout();
                    tracing::warn!(
                        correlation_id = correlation_id,
                        route = route_label.as_str(),
                        awb_hash = %awb_hash,
                        attempt = attempt,
                        is_write = is_write,
                        is_connect = is_connect,
                        is_timeout = is_timeout,
                        "Upstream TMS HTTP transport failure"
                    );
                    self.telemetry.record_server_failure(None);

                    if is_connect {
                        if !is_write && attempt < max_attempts {
                            if let Some(backoff) = compute_read_backoff(attempt) {
                                if backoff + Duration::from_secs(1) < deadline.remaining() {
                                    tokio::time::sleep(backoff).await;
                                    continue;
                                }
                            }
                        }
                        return Err(GatewayError::upstream_connect_failed(
                            is_timeout,
                            "Failed to establish TCP/TLS connection to upstream TMS",
                        ));
                    }

                    if is_write {
                        // CRITICAL: Never retry after post-send timeout or socket drop; classify as AMBIGUOUS_WRITE.
                        self.metrics.record_ambiguous_write(route_label);
                        return Err(GatewayError::ambiguous_write(
                            "WRITE_TIMEOUT",
                            "Write transmission state uncertain after upstream timeout or drop",
                            None,
                            is_timeout,
                        ));
                    }

                    if attempt < max_attempts {
                        if let Some(backoff) = compute_read_backoff(attempt) {
                            if backoff + Duration::from_secs(1) < deadline.remaining() {
                                tokio::time::sleep(backoff).await;
                                continue;
                            }
                        }
                    }

                    return Err(GatewayError::transient_read(
                        if is_timeout {
                            "READ_TIMEOUT"
                        } else {
                            "UPSTREAM_TRANSPORT_ERROR"
                        },
                        "Upstream TMS read failed",
                        None,
                        is_timeout,
                    ));
                }
            };

            let status = resp.status();
            let status_u16 = status.as_u16();
            self.metrics
                .record_upstream_attempt(route_label, status_u16, attempt_elapsed);

            if status == StatusCode::TOO_MANY_REQUESTS {
                self.telemetry.record_rate_limit();
                let retry_after = parse_retry_after(resp.headers());
                self.rate_limiter
                    .notify_rate_limited(&tenant_hash, retry_after)
                    .await;
                self.metrics.record_rate_limited_429(route_label);
                let retry_after_secs = ceil_seconds(retry_after).max(1);

                tracing::warn!(
                    correlation_id = correlation_id,
                    route = route_label.as_str(),
                    awb_hash = %awb_hash,
                    attempt = attempt,
                    is_write = is_write,
                    retry_after_seconds = retry_after_secs,
                    "Upstream TMS returned 429 rate limit"
                );

                // Respect WRITE_RETRY_ON_429 (disabled by default) and deadline budget;
                // never shorten Retry-After.
                let can_retry_429 = if is_write {
                    self.write_retry_on_429 && attempt < max_attempts
                } else {
                    attempt < max_attempts
                };

                if can_retry_429 && retry_after + Duration::from_secs(1) < deadline.remaining() {
                    tokio::select! {
                        _ = self.shutdown_notify.notified() => return Err(GatewayError::draining()),
                        _ = tokio::time::sleep(retry_after) => continue,
                    }
                }

                return Err(GatewayError::rate_limited(
                    retry_after_secs,
                    Some(status_u16),
                ));
            }

            if status == StatusCode::UNAUTHORIZED || status == StatusCode::FORBIDDEN {
                self.metrics.record_auth_error(AuthScopeLabel::Upstream);
                tracing::warn!(
                    correlation_id = correlation_id,
                    route = route_label.as_str(),
                    awb_hash = %awb_hash,
                    upstream_status = status_u16,
                    auth_scope = "upstream",
                    "Upstream TMS rejected tenant API key"
                );
                return Err(GatewayError::upstream_auth(
                    status_u16,
                    format!("Upstream TMS rejected credentials (HTTP {status_u16})"),
                ));
            }

            if status.is_server_error() {
                self.telemetry.record_server_failure(Some(status_u16));
                let raw_text = resp.text().await.unwrap_or_default();
                let (code, msg) = parse_upstream_error(&raw_text);

                tracing::warn!(
                    correlation_id = correlation_id,
                    route = route_label.as_str(),
                    awb_hash = %awb_hash,
                    upstream_status = status_u16,
                    attempt = attempt,
                    is_write = is_write,
                    "Upstream TMS 5xx error"
                );

                // MANDATORY SAFETY RULE: Never retry writes after 5xx.
                if is_write {
                    self.metrics.record_ambiguous_write(route_label);
                    return Err(GatewayError::ambiguous_write(
                        "WRITE_UPSTREAM_5XX",
                        format!(
                            "Upstream TMS returned {status_u16} on write{}: {msg}",
                            code.map(|c| format!(" ({c})")).unwrap_or_default()
                        ),
                        Some(status_u16),
                        false,
                    ));
                }

                if attempt < max_attempts {
                    if let Some(backoff) = compute_read_backoff(attempt) {
                        if backoff + Duration::from_secs(1) < deadline.remaining() {
                            tokio::time::sleep(backoff).await;
                            continue;
                        }
                    }
                }

                return Err(GatewayError::transient_read(
                    code.unwrap_or_else(|| "UPSTREAM_5XX".to_string()),
                    msg,
                    Some(status_u16),
                    status == StatusCode::GATEWAY_TIMEOUT,
                ));
            }

            if status.is_client_error() {
                self.telemetry.record_success(status_u16);
                let raw_text = resp.text().await.unwrap_or_default();
                let (code, msg) = parse_upstream_error(&raw_text);
                return Err(GatewayError::validation(
                    status,
                    code.unwrap_or_else(|| format!("UPSTREAM_{status_u16}")),
                    msg,
                    Some(status_u16),
                    false,
                ));
            }

            // Confirmed 2xx upstream status: decode typed payload; never fabricate success on corrupt JSON.
            self.telemetry.record_success(status_u16);
            let parsed = resp.json::<T>().await.map_err(|_| {
                if is_write {
                    self.metrics.record_ambiguous_write(route_label);
                    GatewayError::ambiguous_write(
                        "WRITE_INVALID_UPSTREAM_BODY",
                        "Upstream returned 2xx on write with unreadable JSON payload",
                        Some(status_u16),
                        false,
                    )
                } else {
                    GatewayError::transient_read(
                        "READ_INVALID_UPSTREAM_BODY",
                        "Upstream returned invalid JSON payload",
                        Some(status_u16),
                        false,
                    )
                }
            })?;

            tracing::info!(
                correlation_id = correlation_id,
                route = route_label.as_str(),
                awb_hash = %awb_hash,
                upstream_status = status_u16,
                attempt = attempt,
                latency_ms = attempt_elapsed.as_millis() as u64,
                "Completed upstream TMS call"
            );

            return Ok(parsed);
        }

        if is_write {
            self.metrics.record_ambiguous_write(route_label);
            Err(GatewayError::ambiguous_write(
                "WRITE_ATTEMPTS_EXHAUSTED",
                "Write attempts exhausted without confirmation",
                None,
                false,
            ))
        } else {
            Err(GatewayError::transient_read(
                "READ_RETRIES_EXHAUSTED",
                "Read retries exhausted",
                None,
                false,
            ))
        }
    }
}

pub fn parse_retry_after(headers: &HeaderMap) -> Duration {
    let Some(raw) = headers
        .get(reqwest::header::RETRY_AFTER)
        .and_then(|v| v.to_str().ok())
        .map(str::trim)
        .filter(|s| !s.is_empty())
    else {
        return Duration::from_secs(2);
    };

    if let Ok(secs) = raw.parse::<f64>() {
        if secs.is_finite() && secs > 0.0 {
            return Duration::from_secs_f64(secs.max(1.0));
        }
    }

    if let Ok(dt) = chrono::DateTime::parse_from_rfc2822(raw) {
        let delta = dt.with_timezone(&Utc) - Utc::now();
        if delta.num_seconds() > 0 {
            return Duration::from_secs(delta.num_seconds() as u64);
        }
        return Duration::from_secs(1);
    }

    Duration::from_secs(2)
}

fn ceil_seconds(d: Duration) -> u64 {
    let secs = d.as_secs();
    if d.subsec_nanos() > 0 {
        secs.saturating_add(1)
    } else {
        secs
    }
}

fn compute_read_backoff(attempt: u32) -> Option<Duration> {
    let base_ms = 500u64.saturating_mul(1u64 << attempt.saturating_sub(1).min(4));
    let jitter_ms = rand::thread_rng().gen_range(0..=350);
    Some(Duration::from_millis((base_ms + jitter_ms).min(8000)))
}

fn parse_upstream_error(body: &str) -> (Option<String>, String) {
    if let Ok(parsed) = serde_json::from_str::<UpstreamErrorBody>(body) {
        if let Some(detail) = parsed.error {
            return (
                detail.code,
                detail
                    .message
                    .unwrap_or_else(|| "Upstream TMS error".to_string()),
            );
        }
    }
    let trimmed = body.trim();
    if trimmed.is_empty() {
        (None, "Empty upstream error response".to_string())
    } else {
        let snippet: String = trimmed.chars().take(300).collect();
        (None, snippet)
    }
}
