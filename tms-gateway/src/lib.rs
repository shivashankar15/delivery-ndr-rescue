pub mod auth;
pub mod config;
pub mod deadline;
pub mod errors;
pub mod logging;
pub mod metrics;
pub mod models;
pub mod rate_limit;
pub mod routes;
pub mod tms_client;

use axum::middleware;
use axum::routing::{get, post};
use axum::Router;
use std::future::Future;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use tokio::net::TcpListener;
use tokio::sync::Notify;

use crate::auth::require_gateway_auth;
use crate::config::Settings;
use crate::metrics::MetricsRegistry;
use crate::rate_limit::{InMemoryRateLimiter, RateLimiter};
use crate::tms_client::{TmsUpstreamClient, UpstreamTelemetry};

#[derive(Clone)]
pub struct AppState {
    pub settings: Arc<Settings>,
    pub rate_limiter: Arc<dyn RateLimiter>,
    pub metrics: Arc<MetricsRegistry>,
    pub telemetry: Arc<UpstreamTelemetry>,
    pub tms: Arc<TmsUpstreamClient>,
    pub draining: Arc<AtomicBool>,
    pub shutdown_notify: Arc<Notify>,
}

impl AppState {
    pub fn build(settings: Settings) -> Result<Self, reqwest::Error> {
        let rate_limiter: Arc<dyn RateLimiter> =
            Arc::new(InMemoryRateLimiter::from_settings(&settings));
        Self::build_with_limiter(settings, rate_limiter)
    }

    pub fn build_with_limiter(
        settings: Settings,
        rate_limiter: Arc<dyn RateLimiter>,
    ) -> Result<Self, reqwest::Error> {
        let settings = Arc::new(settings);
        let metrics = Arc::new(MetricsRegistry::new());
        let telemetry = Arc::new(UpstreamTelemetry::default());
        let draining = Arc::new(AtomicBool::new(false));
        let shutdown_notify = Arc::new(Notify::new());
        let tms = Arc::new(TmsUpstreamClient::new(
            &settings,
            Arc::clone(&rate_limiter),
            Arc::clone(&metrics),
            Arc::clone(&telemetry),
            Arc::clone(&shutdown_notify),
        )?);

        Ok(Self {
            settings,
            rate_limiter,
            metrics,
            telemetry,
            tms,
            draining,
            shutdown_notify,
        })
    }

    pub fn begin_drain(&self) {
        self.draining.store(true, Ordering::SeqCst);
        self.shutdown_notify.notify_waiters();
    }

    pub fn is_draining(&self) -> bool {
        self.draining.load(Ordering::SeqCst)
    }
}

pub fn build_router(state: AppState) -> Router {
    let internal_routes = Router::new()
        .route("/internal/v1/upstream-status", get(routes::upstream_status))
        .route("/internal/v1/ndr", get(routes::get_ndr))
        .route("/internal/v1/shipments/:awb", get(routes::get_shipment))
        .route("/internal/v1/pincodes/:pincode", get(routes::check_pincode))
        .route(
            "/internal/v1/shipments/:awb/reattempt",
            post(routes::post_reattempt),
        )
        .route(
            "/internal/v1/shipments/:awb/address",
            post(routes::post_address),
        )
        .route(
            "/internal/v1/shipments/:awb/payment-mode",
            post(routes::post_payment_mode),
        )
        .route("/internal/v1/shipments/:awb/rto", post(routes::post_rto))
        .route(
            "/internal/v1/shipments/:awb/opt-out",
            post(routes::post_opt_out),
        )
        .route_layer(middleware::from_fn_with_state(
            state.clone(),
            require_gateway_auth,
        ));

    Router::new()
        .route("/healthz", get(routes::healthz))
        .route("/readyz", get(routes::readyz))
        .route("/metrics", get(routes::metrics))
        .merge(internal_routes)
        .with_state(state)
}

/// Serve the Axum app with bounded graceful shutdown:
/// once `shutdown_signal` completes, `/readyz` turns 503 immediately, queued callers
/// abort with `GATEWAY_DRAINING`, and active connections have at most `shutdown_grace()`
/// to finish before terminating.
pub async fn serve_with_graceful_shutdown<F>(
    listener: TcpListener,
    state: AppState,
    shutdown_signal: F,
) -> std::io::Result<()>
where
    F: Future<Output = ()> + Send + 'static,
{
    let router = build_router(state.clone());
    let grace = state.settings.shutdown_grace();
    let drain_state = state.clone();

    let shutdown_trigger = async move {
        shutdown_signal.await;
        tracing::info!(
            shutdown_grace_seconds = grace.as_secs(),
            "Shutdown signal received; entering drain mode"
        );
        drain_state.begin_drain();
    };

    use std::future::IntoFuture;
    let server = axum::serve(listener, router)
        .with_graceful_shutdown(shutdown_trigger)
        .into_future();

    tokio::pin!(server);
    tokio::select! {
        res = &mut server => {
            if let Err(err) = state.rate_limiter.persist_snapshot(true).await {
                tracing::warn!(error = %err, "Failed to persist clean shutdown rate-limit snapshot");
            }
            res
        }
        _ = wait_for_drain_timeout(&state, grace) => {
            tracing::warn!(
                shutdown_grace_seconds = grace.as_secs(),
                "Bounded graceful shutdown deadline reached; terminating remaining connections"
            );
            if let Err(err) = state.rate_limiter.persist_snapshot(true).await {
                tracing::warn!(error = %err, "Failed to persist shutdown rate-limit snapshot");
            }
            Ok(())
        }
    }
}

async fn wait_for_drain_timeout(state: &AppState, grace: std::time::Duration) {
    while !state.is_draining() {
        state.shutdown_notify.notified().await;
    }
    tokio::time::sleep(grace).await;
}
