use axum::body::Body;
use axum::http::{header, Request, StatusCode};
use secrecy::ExposeSecret;
use serde_json::json;
use std::collections::HashMap;
use std::io::Write;
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tempfile::NamedTempFile;
use tokio::net::TcpListener;
use tokio::sync::Notify;
use tower::ServiceExt;
use wiremock::matchers::{header as mock_header, method, path};
use wiremock::{Mock, MockServer, ResponseTemplate};

use tms_gateway::config::Settings;
use tms_gateway::deadline::RequestDeadline;
use tms_gateway::errors::ErrorEnvelope;
use tms_gateway::logging::{hash_awb, normalize_route_pattern, scrub_sensitive};
use tms_gateway::rate_limit::{InMemoryRateLimiter, RateLimitBlock, RateLimiter, RequestPriority};
use tms_gateway::{build_router, serve_with_graceful_shutdown, AppState};

fn base_env(tms_url: &str) -> HashMap<String, String> {
    HashMap::from([
        ("APP_ENV".to_string(), "development".to_string()),
        (
            "GATEWAY_SHARED_SECRET".to_string(),
            "primary-gateway-secret-12345".to_string(),
        ),
        (
            "LOG_HASH_SALT".to_string(),
            "test-salt-value-123456".to_string(),
        ),
        ("TMS_BASE_URL".to_string(), tms_url.to_string()),
        ("STARTUP_QUARANTINE_SECONDS".to_string(), "0".to_string()),
        ("TMS_CONNECT_TIMEOUT_MS".to_string(), "1000".to_string()),
        ("TMS_READ_TIMEOUT_MS".to_string(), "1500".to_string()),
        ("TMS_WRITE_TIMEOUT_MS".to_string(), "1500".to_string()),
        ("GATEWAY_READ_DEADLINE_MS".to_string(), "6000".to_string()),
        ("GATEWAY_WRITE_DEADLINE_MS".to_string(), "4000".to_string()),
        ("SHUTDOWN_GRACE_SECONDS".to_string(), "2".to_string()),
    ])
}

fn settings_from(map: &HashMap<String, String>) -> Settings {
    Settings::from_lookup(|k| map.get(k).cloned()).expect("settings should be valid")
}

fn sample_shipment(awb: &str, status: &str) -> serde_json::Value {
    json!({
        "awb": awb,
        "brand": "Wakefit",
        "status": status,
        "payment_mode": "COD",
        "cod_amount": 399,
        "address": {
            "line1": "108 Civil Lines",
            "landmark": "Near Clock Tower",
            "city": "Mumbai",
            "pincode": "400013"
        },
        "next_attempt": null,
        "payment_link": null,
        "opted_out": false,
        "timeline": [
            { "at": "2026-12-27T08:00:00Z", "event": "DELIVERY_FAILED", "detail": "CUSTOMER_NOT_REACHABLE" }
        ]
    })
}

#[derive(Clone, Default)]
struct LogBuffer(Arc<Mutex<Vec<u8>>>);

impl Write for LogBuffer {
    fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
        self.0.lock().unwrap().extend_from_slice(buf);
        Ok(buf.len())
    }

    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}

impl LogBuffer {
    fn len(&self) -> usize {
        self.0.lock().unwrap().len()
    }

    fn slice_from(&self, offset: usize) -> String {
        let guard = self.0.lock().unwrap();
        let start = offset.min(guard.len());
        String::from_utf8_lossy(&guard[start..]).into_owned()
    }
}

static GLOBAL_TEST_LOGS: std::sync::OnceLock<LogBuffer> = std::sync::OnceLock::new();

fn global_test_log_buffer() -> &'static LogBuffer {
    GLOBAL_TEST_LOGS.get_or_init(|| {
        let buf = LogBuffer::default();
        let writer_buf = buf.clone();
        let subscriber = tracing_subscriber::fmt()
            .json()
            .with_max_level(tracing::Level::INFO)
            .with_writer(move || writer_buf.clone())
            .finish();
        let _ = tracing::subscriber::set_global_default(subscriber);
        tracing::callsite::rebuild_interest_cache();
        buf
    })
}

#[test]
fn test_config_validation_and_safety_defaults() {
    // Missing secret fails closed
    let empty: HashMap<String, String> = HashMap::new();
    assert!(Settings::from_lookup(|k| empty.get(k).cloned()).is_err());

    // Default safety settings when only GATEWAY_SHARED_SECRET is supplied
    let minimal = HashMap::from([(
        "GATEWAY_SHARED_SECRET".to_string(),
        "super-secret-value-9999".to_string(),
    )]);
    let def = settings_from(&minimal);
    assert!(
        !def.write_retry_on_429,
        "WRITE_RETRY_ON_429 must default to false"
    );
    assert_eq!(def.startup_quarantine_seconds, 60);
    assert_eq!(def.tms_rate_limit_per_minute, 25);
    assert_eq!(def.shutdown_grace_seconds, 12);

    // Production enforces strong secret, explicit salt, HTTPS, and bounded shutdown
    let mut prod = base_env("http://insecure-tms.internal");
    prod.insert("APP_ENV".to_string(), "production".to_string());
    assert!(Settings::from_lookup(|k| prod.get(k).cloned()).is_err());

    prod.insert(
        "TMS_BASE_URL".to_string(),
        "https://tms.example.com".to_string(),
    );
    prod.insert(
        "LOG_HASH_SALT".to_string(),
        "dev-only-change-in-production".to_string(),
    );
    assert!(Settings::from_lookup(|k| prod.get(k).cloned()).is_err());

    prod.insert(
        "LOG_HASH_SALT".to_string(),
        "prod-salt-long-enough-123".to_string(),
    );
    assert!(Settings::from_lookup(|k| prod.get(k).cloned()).is_ok());

    // Shutdown grace exceeding write deadline must fail validation
    let mut bad_grace = base_env("http://127.0.0.1:9999");
    bad_grace.insert("SHUTDOWN_GRACE_SECONDS".to_string(), "10".to_string());
    assert!(Settings::from_lookup(|k| bad_grace.get(k).cloned()).is_err());

    // Rate limit > 30 must fail validation
    let mut bad_rl = base_env("http://127.0.0.1:9999");
    bad_rl.insert("TMS_RATE_LIMIT_PER_MINUTE".to_string(), "31".to_string());
    assert!(Settings::from_lookup(|k| bad_rl.get(k).cloned()).is_err());
}

#[tokio::test]
async fn test_dual_secret_auth_rotation_and_gateway_auth_errors() {
    let server = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path("/v1/pincodes/560038"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "pincode": "560038", "valid": true, "serviceable": true
        })))
        .expect(2)
        .mount(&server)
        .await;

    let mut env = base_env(&server.uri());
    env.insert(
        "GATEWAY_SHARED_SECRET_NEXT".to_string(),
        "next-rotated-secret-67890".to_string(),
    );
    let state = AppState::build(settings_from(&env)).unwrap();
    let app = build_router(state.clone());

    // Missing token -> 401 GATEWAY_AUTH
    let bad = app
        .clone()
        .oneshot(
            Request::builder()
                .uri("/internal/v1/pincodes/560038")
                .header("x-tms-api-key", "tenant-1")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(bad.status(), StatusCode::UNAUTHORIZED);
    let bytes = axum::body::to_bytes(bad.into_body(), 1024 * 16)
        .await
        .unwrap();
    let env_err: ErrorEnvelope = serde_json::from_slice(&bytes).unwrap();
    assert_eq!(env_err.error.code, "INVALID_GATEWAY_TOKEN");
    assert!(env_err.error.pre_send);

    // Primary secret accepted
    let ok_primary = app
        .clone()
        .oneshot(
            Request::builder()
                .uri("/internal/v1/pincodes/560038")
                .header("x-gateway-token", "primary-gateway-secret-12345")
                .header("x-tms-api-key", "tenant-1")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(ok_primary.status(), StatusCode::OK);

    // Next rotated secret ALSO accepted simultaneously
    let ok_next = app
        .clone()
        .oneshot(
            Request::builder()
                .uri("/internal/v1/pincodes/560038")
                .header("x-gateway-token", "next-rotated-secret-67890")
                .header("x-tms-api-key", "tenant-1")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(ok_next.status(), StatusCode::OK);

    let metrics_text = state.metrics.render_prometheus();
    assert!(metrics_text.contains("tms_gateway_auth_errors_total{scope=\"gateway\"} 1"));
}

#[tokio::test]
async fn test_healthz_and_readyz_independent_of_temporary_upstream_outage() {
    let server = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path("/v1/shipments/DLV500"))
        .respond_with(ResponseTemplate::new(500).set_body_json(json!({
            "error": { "code": "UPSTREAM_BOOM", "message": "Temp outage" }
        })))
        .mount(&server)
        .await;

    let mut env = base_env(&server.uri());
    env.insert("TMS_READ_MAX_RETRIES".to_string(), "0".to_string());
    let state = AppState::build(settings_from(&env)).unwrap();
    let app = build_router(state.clone());

    // Cause an upstream 500 failure
    let res = app
        .clone()
        .oneshot(
            Request::builder()
                .uri("/internal/v1/shipments/DLV500")
                .header("x-gateway-token", "primary-gateway-secret-12345")
                .header("x-tms-api-key", "tenant-1")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(res.status(), StatusCode::BAD_GATEWAY);

    // /healthz returns 200 OK
    let h = app
        .clone()
        .oneshot(
            Request::builder()
                .uri("/healthz")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(h.status(), StatusCode::OK);

    // /readyz STILL returns 200 OK even though upstream_tms_status is degraded!
    let r = app
        .clone()
        .oneshot(
            Request::builder()
                .uri("/readyz")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(r.status(), StatusCode::OK);
    let r_body: serde_json::Value = serde_json::from_slice(
        &axum::body::to_bytes(r.into_body(), 1024 * 16)
            .await
            .unwrap(),
    )
    .unwrap();
    assert_eq!(r_body["status"], "ready");
    assert_eq!(r_body["upstream_tms_status"], "degraded");

    // Draining causes /readyz to turn 503 immediately
    state.begin_drain();
    let r_drain = app
        .oneshot(
            Request::builder()
                .uri("/readyz")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(r_drain.status(), StatusCode::SERVICE_UNAVAILABLE);
}

#[tokio::test]
async fn test_never_retry_writes_on_5xx_and_preserve_idempotency_key() {
    let server = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path("/v1/shipments/DLV100/reattempt"))
        .and(mock_header("Idempotency-Key", "exact-caller-key-123"))
        .respond_with(ResponseTemplate::new(500).set_body_json(json!({
            "error": { "code": "INTERNAL_ERR", "message": "Database glitch after possible write" }
        })))
        .expect(1) // MUST ONLY BE CALLED ONCE (0 retries after 5xx)
        .mount(&server)
        .await;

    let state = AppState::build(settings_from(&base_env(&server.uri()))).unwrap();
    let app = build_router(state.clone());

    let res = app
        .clone()
        .oneshot(
            Request::builder()
                .method("POST")
                .uri("/internal/v1/shipments/DLV100/reattempt")
                .header(header::CONTENT_TYPE, "application/json")
                .header("x-gateway-token", "primary-gateway-secret-12345")
                .header("x-tms-api-key", "tenant-1")
                .header("idempotency-key", "exact-caller-key-123")
                .body(Body::from(
                    json!({ "date": "2026-12-28", "slot": "morning", "note": "ok" }).to_string(),
                ))
                .unwrap(),
        )
        .await
        .unwrap();

    assert_eq!(res.status(), StatusCode::BAD_GATEWAY);
    let err: ErrorEnvelope = serde_json::from_slice(
        &axum::body::to_bytes(res.into_body(), 1024 * 16)
            .await
            .unwrap(),
    )
    .unwrap();
    assert_eq!(err.error.code, "WRITE_UPSTREAM_5XX");
    assert!(!err.error.pre_send);
    assert!(!err.error.retryable);
    assert_eq!(
        serde_json::to_value(err.error.category).unwrap(),
        json!("AMBIGUOUS_WRITE")
    );

    // Missing Idempotency-Key is rejected before touching TMS
    let no_idem = app
        .oneshot(
            Request::builder()
                .method("POST")
                .uri("/internal/v1/shipments/DLV100/opt-out")
                .header(header::CONTENT_TYPE, "application/json")
                .header("x-gateway-token", "primary-gateway-secret-12345")
                .header("x-tms-api-key", "tenant-1")
                .body(Body::from("{}"))
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(no_idem.status(), StatusCode::BAD_REQUEST);
    let m = state.metrics.render_prometheus();
    assert!(m.contains(
        "tms_gateway_ambiguous_writes_total{route=\"/internal/v1/shipments/:awb/reattempt\"} 1"
    ));
}

#[tokio::test]
async fn test_do_not_shorten_retry_after_and_default_no_write_retry_on_429() {
    let server = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path("/v1/shipments/DLV429/opt-out"))
        .respond_with(
            ResponseTemplate::new(429)
                .insert_header("Retry-After", "90")
                .set_body_json(json!({"error": {"code": "RATE_LIMIT", "message": "Slow down"}})),
        )
        .expect(1) // WRITE_RETRY_ON_429 is false by default -> called once only
        .mount(&server)
        .await;

    let state = AppState::build(settings_from(&base_env(&server.uri()))).unwrap();
    let app = build_router(state.clone());

    let res1 = app
        .clone()
        .oneshot(
            Request::builder()
                .method("POST")
                .uri("/internal/v1/shipments/DLV429/opt-out")
                .header(header::CONTENT_TYPE, "application/json")
                .header("x-gateway-token", "primary-gateway-secret-12345")
                .header("x-tms-api-key", "tenant-429")
                .header("idempotency-key", "idem-429-1")
                .body(Body::from("{}"))
                .unwrap(),
        )
        .await
        .unwrap();

    assert_eq!(res1.status(), StatusCode::TOO_MANY_REQUESTS);
    assert_eq!(
        res1.headers()
            .get(header::RETRY_AFTER)
            .unwrap()
            .to_str()
            .unwrap(),
        "90"
    );
    let err1: ErrorEnvelope = serde_json::from_slice(
        &axum::body::to_bytes(res1.into_body(), 1024 * 16)
            .await
            .unwrap(),
    )
    .unwrap();
    assert_eq!(err1.error.retry_after_seconds, Some(90));

    // Subsequent request for same tenant must be blocked locally by unshortened cooldown (~90s)
    // and never call wiremock!
    let res2 = app
        .oneshot(
            Request::builder()
                .uri("/internal/v1/shipments/DLV429")
                .header("x-gateway-token", "primary-gateway-secret-12345")
                .header("x-tms-api-key", "tenant-429")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(res2.status(), StatusCode::TOO_MANY_REQUESTS);
    let err2: ErrorEnvelope = serde_json::from_slice(
        &axum::body::to_bytes(res2.into_body(), 1024 * 16)
            .await
            .unwrap(),
    )
    .unwrap();
    assert!(err2.error.retry_after_seconds.unwrap() >= 85);
}

#[tokio::test]
async fn test_upstream_auth_pincode_404_read_retries_and_timeout_ambiguity() {
    let server = MockServer::start().await;

    Mock::given(method("GET"))
        .and(path("/v1/shipments/DLV_AUTH"))
        .respond_with(ResponseTemplate::new(401))
        .expect(1)
        .mount(&server)
        .await;

    Mock::given(method("GET"))
        .and(path("/v1/pincodes/00000"))
        .respond_with(ResponseTemplate::new(404))
        .expect(1)
        .mount(&server)
        .await;

    Mock::given(method("GET"))
        .and(path("/v1/shipments/DLV_RETRY"))
        .respond_with(ResponseTemplate::new(502))
        .up_to_n_times(1)
        .mount(&server)
        .await;

    Mock::given(method("GET"))
        .and(path("/v1/shipments/DLV_RETRY"))
        .respond_with(ResponseTemplate::new(200).set_body_json(sample_shipment("DLV_RETRY", "NDR")))
        .expect(1)
        .mount(&server)
        .await;

    Mock::given(method("POST"))
        .and(path("/v1/shipments/DLV_SLOW/rto"))
        .respond_with(
            ResponseTemplate::new(200)
                .set_delay(Duration::from_millis(600))
                .set_body_json(sample_shipment("DLV_SLOW", "RTO_CONFIRMED")),
        )
        .expect(1) // Must NOT retry after timeout!
        .mount(&server)
        .await;

    let mut env = base_env(&server.uri());
    env.insert("TMS_WRITE_TIMEOUT_MS".to_string(), "150".to_string());
    let state = AppState::build(settings_from(&env)).unwrap();
    let app = build_router(state.clone());

    // Upstream 401 -> UPSTREAM_AUTH (not VALIDATION)
    let auth_res = app
        .clone()
        .oneshot(
            Request::builder()
                .uri("/internal/v1/shipments/DLV_AUTH")
                .header("x-gateway-token", "primary-gateway-secret-12345")
                .header("x-tms-api-key", "bad-tenant-key")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(auth_res.status(), StatusCode::UNAUTHORIZED);
    let auth_err: ErrorEnvelope = serde_json::from_slice(
        &axum::body::to_bytes(auth_res.into_body(), 1024 * 16)
            .await
            .unwrap(),
    )
    .unwrap();
    assert_eq!(auth_err.error.code, "UPSTREAM_AUTH_FAILED");

    // Pincode 404 normalization
    let pin_res = app
        .clone()
        .oneshot(
            Request::builder()
                .uri("/internal/v1/pincodes/00000")
                .header("x-gateway-token", "primary-gateway-secret-12345")
                .header("x-tms-api-key", "good-key")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(pin_res.status(), StatusCode::OK);
    let pin_json: serde_json::Value = serde_json::from_slice(
        &axum::body::to_bytes(pin_res.into_body(), 1024 * 16)
            .await
            .unwrap(),
    )
    .unwrap();
    assert_eq!(
        pin_json,
        json!({"pincode": "00000", "valid": false, "serviceable": false})
    );

    // Read 502 recovers cleanly on retry
    let retry_res = app
        .clone()
        .oneshot(
            Request::builder()
                .uri("/internal/v1/shipments/DLV_RETRY")
                .header("x-gateway-token", "primary-gateway-secret-12345")
                .header("x-tms-api-key", "good-key-2")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(retry_res.status(), StatusCode::OK);

    // Write timeout classifies as 504 AMBIGUOUS_WRITE without retrying
    let slow_res = app
        .oneshot(
            Request::builder()
                .method("POST")
                .uri("/internal/v1/shipments/DLV_SLOW/rto")
                .header(header::CONTENT_TYPE, "application/json")
                .header("x-gateway-token", "primary-gateway-secret-12345")
                .header("x-tms-api-key", "good-key-3")
                .header("idempotency-key", "idem-slow-1")
                .header("x-request-deadline-ms", "200")
                .body(Body::from(
                    json!({"reason": "Customer refused"}).to_string(),
                ))
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(slow_res.status(), StatusCode::GATEWAY_TIMEOUT);
    let slow_err: ErrorEnvelope = serde_json::from_slice(
        &axum::body::to_bytes(slow_res.into_body(), 1024 * 16)
            .await
            .unwrap(),
    )
    .unwrap();
    assert_eq!(slow_err.error.code, "WRITE_TIMEOUT");
    assert!(!slow_err.error.pre_send);
}

#[tokio::test]
async fn test_pre_send_connect_failure_and_corrupt_200_write_never_fakes_success() {
    // Point TMS_BASE_URL to an unbound local port so TCP connect fails pre-transmission
    let probe = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let dead_port = probe.local_addr().unwrap().port();
    drop(probe);

    let env = base_env(&format!("http://127.0.0.1:{dead_port}"));
    let state = AppState::build(settings_from(&env)).unwrap();
    let app = build_router(state);

    let connect_res = app
        .oneshot(
            Request::builder()
                .method("POST")
                .uri("/internal/v1/shipments/DLV_CONN/payment-mode")
                .header(header::CONTENT_TYPE, "application/json")
                .header("x-gateway-token", "primary-gateway-secret-12345")
                .header("x-tms-api-key", "key-conn")
                .header("idempotency-key", "idem-conn-1")
                .body(Body::from(json!({"mode": "prepaid"}).to_string()))
                .unwrap(),
        )
        .await
        .unwrap();
    assert!(matches!(
        connect_res.status(),
        StatusCode::BAD_GATEWAY | StatusCode::GATEWAY_TIMEOUT
    ));
    let err: ErrorEnvelope = serde_json::from_slice(
        &axum::body::to_bytes(connect_res.into_body(), 1024 * 16)
            .await
            .unwrap(),
    )
    .unwrap();
    assert!(matches!(
        err.error.code.as_str(),
        "UPSTREAM_CONNECT_FAILED" | "UPSTREAM_CONNECT_TIMEOUT"
    ));
    assert!(err.error.pre_send);

    // Corrupt 200 payload on write must NEVER return 200 OK
    let server = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path("/v1/shipments/DLV_BADJSON/address"))
        .respond_with(ResponseTemplate::new(200).set_body_string("{not-valid-json"))
        .mount(&server)
        .await;
    let state2 = AppState::build(settings_from(&base_env(&server.uri()))).unwrap();
    let app2 = build_router(state2);
    let bad_json_res = app2
        .oneshot(
            Request::builder()
                .method("POST")
                .uri("/internal/v1/shipments/DLV_BADJSON/address")
                .header(header::CONTENT_TYPE, "application/json")
                .header("x-gateway-token", "primary-gateway-secret-12345")
                .header("x-tms-api-key", "key-json")
                .header("idempotency-key", "idem-badjson")
                .body(Body::from(
                    json!({"line1": "12 MG Rd", "landmark": "ATM", "city": "BLR", "pincode": "560038"}).to_string(),
                ))
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(bad_json_res.status(), StatusCode::BAD_GATEWAY);
}

#[tokio::test]
async fn test_startup_quarantine_and_persistent_snapshot_across_restarts() {
    let notify = Notify::new();

    // 1. Ephemeral startup quarantine blocks LOW polling & rejects HIGH if deadline < quarantine
    let limiter = InMemoryRateLimiter::new(
        25,
        3,
        Duration::from_secs(10),
        Duration::from_secs(300),
        None,
    );
    let deadline_short = RequestDeadline::from_duration(Duration::from_millis(500));
    let low_block = limiter
        .acquire("tenant-a", RequestPriority::Low, &deadline_short, &notify)
        .await
        .unwrap_err();
    assert!(matches!(
        low_block,
        RateLimitBlock::StartupQuarantine { .. }
    ));

    let high_block = limiter
        .acquire("tenant-a", RequestPriority::High, &deadline_short, &notify)
        .await
        .unwrap_err();
    assert!(matches!(
        high_block,
        RateLimitBlock::StartupQuarantine { .. }
    ));

    // 2. Persistent state file preserves 429 cooldown across clean shutdown & restart
    let snap_file = NamedTempFile::new().unwrap();
    let snap_path = snap_file.path().to_path_buf();
    {
        let first = InMemoryRateLimiter::new(
            25,
            3,
            Duration::from_secs(0),
            Duration::from_secs(300),
            Some(snap_path.clone()),
        );
        first
            .notify_rate_limited("tenant-persist", Duration::from_secs(90))
            .await;
        first.persist_snapshot(true).await.unwrap();
    }

    // Boot second instance after clean shutdown: quarantine lifts AND 90s cooldown remains intact!
    let restored = InMemoryRateLimiter::new(
        25,
        3,
        Duration::from_secs(60),
        Duration::from_secs(300),
        Some(snap_path),
    );
    assert!(restored.quarantine_remaining().await.is_none());
    let dl = RequestDeadline::from_duration(Duration::from_secs(5));
    let cooldown = restored
        .acquire("tenant-persist", RequestPriority::High, &dl, &notify)
        .await
        .unwrap_err();
    match cooldown {
        RateLimitBlock::Cooldown { retry_after } => assert!(retry_after.as_secs() >= 85),
        other => panic!("expected Cooldown, got {other:?}"),
    }
}

#[tokio::test]
async fn test_graceful_shutdown_drains_cleanly_within_budget() {
    let server = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path("/v1/pincodes/560038"))
        .respond_with(
            ResponseTemplate::new(200)
                .set_delay(Duration::from_millis(120))
                .set_body_json(json!({"pincode": "560038", "valid": true, "serviceable": true})),
        )
        .mount(&server)
        .await;

    let env = base_env(&server.uri());
    let state = AppState::build(settings_from(&env)).unwrap();
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();

    let trigger = Arc::new(Notify::new());
    let trigger_wait = Arc::clone(&trigger);
    let srv_state = state.clone();
    let handle = tokio::spawn(async move {
        serve_with_graceful_shutdown(listener, srv_state, async move {
            trigger_wait.notified().await;
        })
        .await
    });

    let client = reqwest::Client::new();
    let inflight = tokio::spawn({
        let client = client.clone();
        async move {
            client
                .get(format!("http://{addr}/internal/v1/pincodes/560038"))
                .header("x-gateway-token", "primary-gateway-secret-12345")
                .header("x-tms-api-key", "tenant-shut")
                .send()
                .await
                .unwrap()
        }
    });

    tokio::time::sleep(Duration::from_millis(30)).await;
    trigger.notify_one();

    // In-flight request finishes 200 OK cleanly
    let inflight_resp = inflight.await.unwrap();
    assert_eq!(inflight_resp.status(), StatusCode::OK);
    assert!(state.is_draining());
    handle.await.unwrap().unwrap();
}

#[tokio::test]
async fn test_pii_safe_logging_and_low_cardinality_metrics() {
    let raw_phone = "+91 9876543210";
    let raw_awb = "DLV9E9F100000";
    let raw_secret = "secret-bearer-token-xyz";
    let scrubbed = scrub_sensitive(&format!(
        "Failed for customer {raw_phone} on {raw_awb} using Bearer {raw_secret}"
    ));
    assert!(!scrubbed.contains("9876543210"));
    assert!(!scrubbed.contains(raw_awb));
    assert!(!scrubbed.contains(raw_secret));
    assert!(scrubbed.contains("[PHONE_REDACTED]"));
    assert!(scrubbed.contains("[AWB_REDACTED]"));
    assert!(scrubbed.contains("Bearer [REDACTED]"));

    assert_eq!(
        normalize_route_pattern("/internal/v1/shipments/DLV9E9F100000/reattempt"),
        "/internal/v1/shipments/:awb/reattempt"
    );
    assert_eq!(hash_awb("salt-1", raw_awb), hash_awb("salt-1", raw_awb));
    assert_ne!(hash_awb("salt-1", raw_awb), raw_awb);

    // Capture real tracing JSON output across an /address update containing phone + street address
    let log_buf = global_test_log_buffer();
    tracing::callsite::rebuild_interest_cache();

    let server = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path("/v1/shipments/DLV9E9F100000/address"))
        .respond_with(
            ResponseTemplate::new(200).set_body_json(sample_shipment("DLV9E9F100000", "NDR")),
        )
        .mount(&server)
        .await;

    let state = AppState::build(settings_from(&base_env(&server.uri()))).unwrap();
    let app = build_router(state.clone());

    let log_offset = log_buf.len();

    let res = app
        .clone()
        .oneshot(
            Request::builder()
                .method("POST")
                .uri("/internal/v1/shipments/DLV9E9F100000/address")
                .header(header::CONTENT_TYPE, "application/json")
                .header("x-gateway-token", "primary-gateway-secret-12345")
                .header("x-tms-api-key", "super-secret-tms-key-999")
                .header("idempotency-key", "idem-log-test-1")
                .body(Body::from(
                    json!({
                        "line1": "Flat 999 Secret Residency",
                        "landmark": "Near Hidden Gate",
                        "city": "Bengaluru",
                        "pincode": "560038"
                    })
                    .to_string(),
                ))
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(res.status(), StatusCode::OK);

    let logs = log_buf.slice_from(log_offset);
    let expected_hash = hash_awb(
        state.settings.log_hash_salt.expose_secret(),
        "DLV9E9F100000",
    );
    assert!(
        logs.contains(&expected_hash),
        "logs missing expected_hash={expected_hash}, got: {logs}"
    );
    assert!(
        logs.contains("/internal/v1/shipments/:awb/address"),
        "logs missing route template, got: {logs}"
    );
    assert!(!logs.contains("DLV9E9F100000"));
    assert!(!logs.contains("Flat 999 Secret Residency"));
    assert!(!logs.contains("primary-gateway-secret-12345"));
    assert!(!logs.contains("super-secret-tms-key-999"));
    assert!(!logs.contains("560038"));

    let metrics_resp = app
        .oneshot(
            Request::builder()
                .uri("/metrics")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(metrics_resp.status(), StatusCode::OK);
    let metrics_text = String::from_utf8(
        axum::body::to_bytes(metrics_resp.into_body(), 1024 * 64)
            .await
            .unwrap()
            .to_vec(),
    )
    .unwrap();
    assert!(metrics_text.contains("tms_gateway_requests_total"));
    assert!(!metrics_text.contains("DLV9E9F100000"));
    assert!(!metrics_text.contains(&expected_hash));
    assert!(!metrics_text.contains("super-secret-tms-key-999"));
}

#[tokio::test]
async fn test_deadline_header_validation_and_budget_bounds() {
    let mut headers = axum::http::HeaderMap::new();
    headers.insert("x-request-deadline-ms", "0".parse().unwrap());
    let zero_err = RequestDeadline::from_headers(&headers, Duration::from_secs(15)).unwrap_err();
    assert_eq!(zero_err.http_status, StatusCode::BAD_REQUEST);
    assert_eq!(zero_err.detail.code, "INVALID_DEADLINE_HEADER");

    headers.insert("x-request-deadline-ms", "not-a-number".parse().unwrap());
    let nan_err = RequestDeadline::from_headers(&headers, Duration::from_secs(15)).unwrap_err();
    assert_eq!(nan_err.http_status, StatusCode::BAD_REQUEST);

    // Caller deadline smaller than server max budget is honored cleanly
    headers.insert("x-request-deadline-ms", "250".parse().unwrap());
    let bounded = RequestDeadline::from_headers(&headers, Duration::from_secs(15)).unwrap();
    assert!(bounded.total_budget() <= Duration::from_millis(250));

    // Caller deadline larger than server max budget is clamped down to server max
    headers.insert("x-request-deadline-ms", "999999".parse().unwrap());
    let clamped = RequestDeadline::from_headers(&headers, Duration::from_secs(15)).unwrap();
    assert_eq!(clamped.total_budget(), Duration::from_secs(15));
}

#[tokio::test]
async fn test_queued_rate_limiter_aborts_immediately_on_drain() {
    let limiter = Arc::new(InMemoryRateLimiter::new(
        1,
        0,
        Duration::from_secs(0),
        Duration::from_secs(300),
        None,
    ));
    let notify = Arc::new(Notify::new());
    let dl = RequestDeadline::from_duration(Duration::from_secs(70));

    // Consume the 1 slot
    limiter
        .acquire("tenant-q", RequestPriority::High, &dl, &notify)
        .await
        .unwrap();

    // Second caller waits in rate limiter queue
    let limiter_wait = Arc::clone(&limiter);
    let notify_wait = Arc::clone(&notify);
    let queued = tokio::spawn(async move {
        let dl2 = RequestDeadline::from_duration(Duration::from_secs(70));
        limiter_wait
            .acquire("tenant-q", RequestPriority::High, &dl2, &notify_wait)
            .await
    });

    tokio::time::sleep(Duration::from_millis(30)).await;
    notify.notify_waiters();

    let res = queued.await.unwrap();
    assert_eq!(res, Err(RateLimitBlock::Draining));
}

#[test]
fn test_error_envelope_serialization_and_retry_after_http_date() {
    use tms_gateway::errors::GatewayError;
    use tms_gateway::tms_client::parse_retry_after;

    let env = GatewayError::ambiguous_write(
        "WRITE_UPSTREAM_5XX",
        "Upstream failed for customer 9876543210 on DLV9E9F100000",
        Some(500),
        false,
    )
    .envelope();
    let json_val = serde_json::to_value(&env).unwrap();
    assert_eq!(json_val["error"]["category"], "AMBIGUOUS_WRITE");
    assert_eq!(json_val["error"]["pre_send"], false);
    assert_eq!(json_val["error"]["retryable"], false);
    assert!(!json_val["error"]["message"]
        .as_str()
        .unwrap()
        .contains("9876543210"));
    assert!(!json_val["error"]["message"]
        .as_str()
        .unwrap()
        .contains("DLV9E9F100000"));

    // Do not shorten large Retry-After (e.g. 240s)
    let mut hdrs = reqwest::header::HeaderMap::new();
    hdrs.insert(reqwest::header::RETRY_AFTER, "240".parse().unwrap());
    assert_eq!(parse_retry_after(&hdrs), Duration::from_secs(240));

    // HTTP-date format (future RFC 2822 timestamp ~ 45s from now) is parsed without shortening
    let future = (chrono::Utc::now() + chrono::Duration::seconds(45)).to_rfc2822();
    hdrs.insert(reqwest::header::RETRY_AFTER, future.parse().unwrap());
    let parsed_date = parse_retry_after(&hdrs);
    assert!(parsed_date >= Duration::from_secs(40));
}

#[tokio::test]
async fn test_safe_json_rejects_malformed_body_without_pii_echo() {
    let state = AppState::build(settings_from(&base_env("http://127.0.0.1:9999"))).unwrap();
    let app = build_router(state);

    let res = app
        .oneshot(
            Request::builder()
                .method("POST")
                .uri("/internal/v1/shipments/DLV_JSON/address")
                .header(header::CONTENT_TYPE, "application/json")
                .header("x-gateway-token", "primary-gateway-secret-12345")
                .header("x-tms-api-key", "tenant-json")
                .header("idempotency-key", "idem-bad-body")
                .body(Body::from(
                    r#"{"line1": "Private Street 9876543210", "pincode": 560038"#,
                ))
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(res.status(), StatusCode::BAD_REQUEST);
    let body_bytes = axum::body::to_bytes(res.into_body(), 1024 * 16)
        .await
        .unwrap();
    let err: ErrorEnvelope = serde_json::from_slice(&body_bytes).unwrap();
    assert_eq!(err.error.code, "INVALID_REQUEST_BODY");
    assert!(err.error.pre_send);
    let raw = String::from_utf8_lossy(&body_bytes);
    assert!(!raw.contains("Private Street"));
    assert!(!raw.contains("9876543210"));
}

#[tokio::test]
async fn test_clean_boot_preserves_429_cooldown_across_subsequent_crash() {
    let snap_file = NamedTempFile::new().unwrap();
    let snap_path = snap_file.path().to_path_buf();
    let notify = Notify::new();

    {
        let first = InMemoryRateLimiter::new(
            25,
            3,
            Duration::from_secs(0),
            Duration::from_secs(300),
            Some(snap_path.clone()),
        );
        first
            .notify_rate_limited("tenant-crash", Duration::from_secs(90))
            .await;
        first.persist_snapshot(true).await.unwrap();
    }

    // Boot 2: clean shutdown lifts quarantine and marks disk snapshot dirty WHILE keeping cooldowns.
    let _second = InMemoryRateLimiter::new(
        25,
        3,
        Duration::from_secs(60),
        Duration::from_secs(300),
        Some(snap_path.clone()),
    );
    drop(_second); // Simulate uncoordinated crash without persist_snapshot(true)

    // Boot 3 after crash: both startup quarantine (60s) AND remaining 90s cooldown must survive!
    let third = InMemoryRateLimiter::new(
        25,
        3,
        Duration::from_secs(60),
        Duration::from_secs(300),
        Some(snap_path),
    );
    assert!(third.quarantine_remaining().await.is_some());
    assert_eq!(third.active_cooldown_tenants().await, 1);

    let dl = RequestDeadline::from_duration(Duration::from_secs(5));
    let blocked = third
        .acquire("tenant-crash", RequestPriority::High, &dl, &notify)
        .await
        .unwrap_err();
    assert!(matches!(blocked, RateLimitBlock::StartupQuarantine { .. }));
}
