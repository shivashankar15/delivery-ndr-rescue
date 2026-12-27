use axum::extract::{FromRequest, Path, Query, Request, State};
use axum::http::{header::CONTENT_TYPE, HeaderMap, HeaderValue, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::Json;
use serde::de::DeserializeOwned;
use serde::Deserialize;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Instant;

/// Custom JSON extractor that maps deserialization failures to structured PII-safe `ErrorEnvelope`
/// without echoing raw request body fragments (such as addresses or phone numbers).
pub struct SafeJson<T>(pub T);

#[axum::async_trait]
impl<S, T> FromRequest<S> for SafeJson<T>
where
    T: DeserializeOwned,
    S: Send + Sync,
{
    type Rejection = GatewayError;

    async fn from_request(req: Request, state: &S) -> Result<Self, Self::Rejection> {
        match Json::<T>::from_request(req, state).await {
            Ok(Json(val)) => Ok(Self(val)),
            Err(_) => Err(GatewayError::validation(
                StatusCode::BAD_REQUEST,
                "INVALID_REQUEST_BODY",
                "Invalid JSON request payload",
                None,
                true,
            )),
        }
    }
}

use crate::auth::extract_tms_api_key;
use crate::deadline::RequestDeadline;
use crate::errors::GatewayError;
use crate::metrics::{HttpMethodLabel, PriorityLabel, RouteLabel};
use crate::models::{
    AddressUpdateRequest, HealthResponse, OptOutRequest, PaymentModeRequest, ReadyResponse,
    ReattemptRequest, RtoConfirmRequest, UpstreamStatusResponse,
};
use crate::rate_limit::RequestPriority;
use crate::AppState;

static CORRELATION_SEQ: AtomicU64 = AtomicU64::new(1);

#[derive(Debug, Deserialize)]
pub struct NdrQuery {
    pub status: Option<String>,
    pub page: Option<u32>,
    pub per_page: Option<u32>,
    pub awb: Option<String>,
}

fn correlation_id(headers: &HeaderMap) -> String {
    headers
        .get("x-correlation-id")
        .and_then(|v| v.to_str().ok())
        .map(str::trim)
        .filter(|s| !s.is_empty() && s.len() <= 128)
        .map(ToString::to_string)
        .unwrap_or_else(|| format!("gw-{}", CORRELATION_SEQ.fetch_add(1, Ordering::Relaxed)))
}

fn extract_priority(headers: &HeaderMap) -> RequestPriority {
    RequestPriority::from_header(
        headers
            .get("x-request-priority")
            .and_then(|v| v.to_str().ok()),
    )
}

fn extract_idempotency_key(headers: &HeaderMap) -> Result<String, GatewayError> {
    let val = headers
        .get("idempotency-key")
        .and_then(|v| v.to_str().ok())
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| {
            GatewayError::validation(
                StatusCode::BAD_REQUEST,
                "MISSING_IDEMPOTENCY_KEY",
                "POST write endpoints require a non-empty Idempotency-Key header",
                None,
                true,
            )
        })?;
    Ok(val.to_string())
}

fn record_outcome<T>(
    state: &AppState,
    route: RouteLabel,
    method: HttpMethodLabel,
    priority: PriorityLabel,
    started: Instant,
    res: &Result<T, GatewayError>,
) {
    let elapsed = started.elapsed();
    match res {
        Ok(_) => state
            .metrics
            .record_request(route, method, 200, "NONE", priority, elapsed),
        Err(err) => state.metrics.record_request(
            route,
            method,
            err.http_status.as_u16(),
            err.detail.category.as_metric_label(),
            priority,
            elapsed,
        ),
    }
}

pub async fn healthz(State(state): State<AppState>) -> Json<HealthResponse> {
    let started = Instant::now();
    state.metrics.record_request(
        RouteLabel::Healthz,
        HttpMethodLabel::Get,
        200,
        "NONE",
        PriorityLabel::High,
        started.elapsed(),
    );
    Json(HealthResponse {
        status: "ok",
        service: "tms-gateway",
        version: env!("CARGO_PKG_VERSION"),
    })
}

pub async fn readyz(State(state): State<AppState>) -> Response {
    let started = Instant::now();
    let draining = state.is_draining();
    let limiter_ready = state.rate_limiter.is_ready().await;
    let quarantine_rem = state.rate_limiter.quarantine_remaining().await;
    let (upstream_status, _, _, _) = state.telemetry.snapshot().await;

    // Separate gateway readiness from temporary upstream TMS degradation:
    // temporary upstream outages NEVER cause /readyz to fail with 503.
    let is_ready = !draining && limiter_ready;
    let http_status = if is_ready {
        StatusCode::OK
    } else {
        StatusCode::SERVICE_UNAVAILABLE
    };
    let status_text = if draining {
        "draining"
    } else if limiter_ready {
        "ready"
    } else {
        "not_ready"
    };

    state.metrics.record_request(
        RouteLabel::Readyz,
        HttpMethodLabel::Get,
        http_status.as_u16(),
        if is_ready { "NONE" } else { "GATEWAY_DRAINING" },
        PriorityLabel::High,
        started.elapsed(),
    );

    let body = ReadyResponse {
        status: status_text,
        draining,
        rate_limiter_backend: state.rate_limiter.backend_name(),
        startup_quarantine_active: quarantine_rem.is_some(),
        startup_quarantine_remaining_seconds: quarantine_rem.map(|d| d.as_secs()).unwrap_or(0),
        upstream_tms_status: upstream_status,
    };
    (http_status, Json(body)).into_response()
}

pub async fn metrics(State(state): State<AppState>) -> Response {
    let body = state.metrics.render_prometheus();
    let mut resp = (StatusCode::OK, body).into_response();
    resp.headers_mut().insert(
        CONTENT_TYPE,
        HeaderValue::from_static("text/plain; version=0.0.4; charset=utf-8"),
    );
    resp
}

pub async fn upstream_status(State(state): State<AppState>) -> Json<UpstreamStatusResponse> {
    let started = Instant::now();
    let (
        upstream_tms_status,
        consecutive_upstream_5xx,
        last_upstream_status,
        last_upstream_event_at,
    ) = state.telemetry.snapshot().await;
    let active_429_cooldown_tenants = state.rate_limiter.active_cooldown_tenants().await;
    let quarantine_rem = state.rate_limiter.quarantine_remaining().await;

    state.metrics.record_request(
        RouteLabel::UpstreamStatus,
        HttpMethodLabel::Get,
        200,
        "NONE",
        PriorityLabel::High,
        started.elapsed(),
    );

    Json(UpstreamStatusResponse {
        upstream_tms_status,
        consecutive_upstream_5xx,
        last_upstream_status,
        last_upstream_event_at,
        active_429_cooldown_tenants,
        startup_quarantine_active: quarantine_rem.is_some(),
        startup_quarantine_remaining_seconds: quarantine_rem.map(|d| d.as_secs()).unwrap_or(0),
    })
}

pub async fn get_ndr(
    State(state): State<AppState>,
    headers: HeaderMap,
    Query(q): Query<NdrQuery>,
) -> Result<Json<crate::models::TmsNdrPage>, GatewayError> {
    let started = Instant::now();
    let priority = extract_priority(&headers);
    let corr = correlation_id(&headers);

    let res = async {
        if state.is_draining() {
            return Err(GatewayError::draining());
        }
        let api_key = extract_tms_api_key(&headers)?;
        let deadline =
            RequestDeadline::from_headers(&headers, state.settings.gateway_read_deadline())?;

        if let Some(ref awb) = q.awb {
            state
                .tms
                .get_ndr(
                    &api_key,
                    &[("awb", awb.as_str())],
                    Some(awb.as_str()),
                    priority,
                    &deadline,
                    &corr,
                )
                .await
        } else {
            let status_str = q.status.clone().unwrap_or_else(|| "open".to_string());
            let page_str = q.page.unwrap_or(1).to_string();
            let per_page_str = q.per_page.unwrap_or(50).clamp(1, 200).to_string();
            state
                .tms
                .get_ndr(
                    &api_key,
                    &[
                        ("status", status_str.as_str()),
                        ("page", page_str.as_str()),
                        ("per_page", per_page_str.as_str()),
                    ],
                    None,
                    priority,
                    &deadline,
                    &corr,
                )
                .await
        }
    }
    .await;

    record_outcome(
        &state,
        RouteLabel::Ndr,
        HttpMethodLabel::Get,
        priority.as_metric_label(),
        started,
        &res,
    );
    res.map(Json)
}

pub async fn get_shipment(
    State(state): State<AppState>,
    headers: HeaderMap,
    Path(awb): Path<String>,
) -> Result<Json<crate::models::TmsShipment>, GatewayError> {
    let started = Instant::now();
    let priority = extract_priority(&headers);
    let corr = correlation_id(&headers);

    let res = async {
        if state.is_draining() {
            return Err(GatewayError::draining());
        }
        let api_key = extract_tms_api_key(&headers)?;
        let deadline =
            RequestDeadline::from_headers(&headers, state.settings.gateway_read_deadline())?;
        state
            .tms
            .get_shipment(&api_key, &awb, priority, &deadline, &corr)
            .await
    }
    .await;

    record_outcome(
        &state,
        RouteLabel::ShipmentGet,
        HttpMethodLabel::Get,
        priority.as_metric_label(),
        started,
        &res,
    );
    res.map(Json)
}

pub async fn check_pincode(
    State(state): State<AppState>,
    headers: HeaderMap,
    Path(pincode): Path<String>,
) -> Result<Json<crate::models::TmsPincodeResult>, GatewayError> {
    let started = Instant::now();
    let priority = extract_priority(&headers);
    let corr = correlation_id(&headers);

    let res = async {
        if state.is_draining() {
            return Err(GatewayError::draining());
        }
        let api_key = extract_tms_api_key(&headers)?;
        let deadline =
            RequestDeadline::from_headers(&headers, state.settings.gateway_read_deadline())?;
        state
            .tms
            .check_pincode(&api_key, &pincode, priority, &deadline, &corr)
            .await
    }
    .await;

    record_outcome(
        &state,
        RouteLabel::PincodeCheck,
        HttpMethodLabel::Get,
        priority.as_metric_label(),
        started,
        &res,
    );
    res.map(Json)
}

pub async fn post_reattempt(
    State(state): State<AppState>,
    headers: HeaderMap,
    Path(awb): Path<String>,
    SafeJson(payload): SafeJson<ReattemptRequest>,
) -> Result<Json<crate::models::TmsShipment>, GatewayError> {
    let body = serde_json::json!({
        "date": payload.date,
        "slot": payload.slot,
        "note": payload.note,
    });
    handle_write(
        state,
        headers,
        &awb,
        &format!("/v1/shipments/{awb}/reattempt"),
        RouteLabel::Reattempt,
        body,
    )
    .await
}

pub async fn post_address(
    State(state): State<AppState>,
    headers: HeaderMap,
    Path(awb): Path<String>,
    SafeJson(payload): SafeJson<AddressUpdateRequest>,
) -> Result<Json<crate::models::TmsShipment>, GatewayError> {
    let body = serde_json::json!({
        "line1": payload.line1,
        "landmark": payload.landmark,
        "city": payload.city,
        "pincode": payload.pincode,
    });
    handle_write(
        state,
        headers,
        &awb,
        &format!("/v1/shipments/{awb}/address"),
        RouteLabel::AddressUpdate,
        body,
    )
    .await
}

pub async fn post_payment_mode(
    State(state): State<AppState>,
    headers: HeaderMap,
    Path(awb): Path<String>,
    SafeJson(payload): SafeJson<PaymentModeRequest>,
) -> Result<Json<crate::models::TmsShipment>, GatewayError> {
    let body = serde_json::json!({ "mode": payload.mode });
    handle_write(
        state,
        headers,
        &awb,
        &format!("/v1/shipments/{awb}/payment-mode"),
        RouteLabel::PaymentMode,
        body,
    )
    .await
}

pub async fn post_rto(
    State(state): State<AppState>,
    headers: HeaderMap,
    Path(awb): Path<String>,
    SafeJson(payload): SafeJson<RtoConfirmRequest>,
) -> Result<Json<crate::models::TmsShipment>, GatewayError> {
    let body = serde_json::json!({ "reason": payload.reason });
    handle_write(
        state,
        headers,
        &awb,
        &format!("/v1/shipments/{awb}/rto"),
        RouteLabel::RtoConfirm,
        body,
    )
    .await
}

pub async fn post_opt_out(
    State(state): State<AppState>,
    headers: HeaderMap,
    Path(awb): Path<String>,
    body: Option<SafeJson<OptOutRequest>>,
) -> Result<Json<crate::models::TmsShipment>, GatewayError> {
    let _ = body;
    handle_write(
        state,
        headers,
        &awb,
        &format!("/v1/shipments/{awb}/opt-out"),
        RouteLabel::OptOut,
        serde_json::json!({}),
    )
    .await
}

async fn handle_write(
    state: AppState,
    headers: HeaderMap,
    awb: &str,
    upstream_path: &str,
    route_label: RouteLabel,
    body: serde_json::Value,
) -> Result<Json<crate::models::TmsShipment>, GatewayError> {
    let started = Instant::now();
    let priority = extract_priority(&headers);
    let corr = correlation_id(&headers);

    let res = async {
        if state.is_draining() {
            return Err(GatewayError::draining());
        }
        let api_key = extract_tms_api_key(&headers)?;
        let idem_key = extract_idempotency_key(&headers)?;
        let deadline =
            RequestDeadline::from_headers(&headers, state.settings.gateway_write_deadline())?;
        state
            .tms
            .post_write(
                upstream_path,
                route_label,
                body,
                &api_key,
                &idem_key,
                awb,
                priority,
                &deadline,
                &corr,
            )
            .await
    }
    .await;

    record_outcome(
        &state,
        route_label,
        HttpMethodLabel::Post,
        priority.as_metric_label(),
        started,
        &res,
    );
    res.map(Json)
}
