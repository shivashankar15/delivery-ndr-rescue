use std::net::SocketAddr;
use std::process;
use tokio::net::TcpListener;

use tms_gateway::config::Settings;
use tms_gateway::logging::init_tracing;
use tms_gateway::{serve_with_graceful_shutdown, AppState};

#[tokio::main]
async fn main() {
    let settings = match Settings::from_env() {
        Ok(s) => s,
        Err(err) => {
            eprintln!("Fatal startup configuration error: {err}");
            process::exit(1);
        }
    };

    init_tracing(&settings.log_level);

    let bind_addr: SocketAddr = match format!("{}:{}", settings.host, settings.port).parse() {
        Ok(addr) => addr,
        Err(err) => {
            tracing::error!(error = %err, "Invalid bind address");
            process::exit(1);
        }
    };

    let state = match AppState::build(settings) {
        Ok(s) => s,
        Err(err) => {
            tracing::error!(error = %err, "Failed to construct gateway HTTP state");
            process::exit(1);
        }
    };

    let listener = match TcpListener::bind(bind_addr).await {
        Ok(l) => l,
        Err(err) => {
            tracing::error!(error = %err, addr = %bind_addr, "Failed to bind TCP listener");
            process::exit(1);
        }
    };

    tracing::info!(
        host = %state.settings.host,
        port = state.settings.port,
        rate_limit_rpm = state.settings.tms_rate_limit_per_minute,
        startup_quarantine_seconds = state.settings.startup_quarantine_seconds,
        write_retry_on_429 = state.settings.write_retry_on_429,
        "tms-gateway listening"
    );

    if let Err(err) = serve_with_graceful_shutdown(listener, state, shutdown_signal()).await {
        tracing::error!(error = %err, "tms-gateway server exited with error");
        process::exit(1);
    }
}

async fn shutdown_signal() {
    let ctrl_c = async {
        let _ = tokio::signal::ctrl_c().await;
    };

    #[cfg(unix)]
    let terminate = async {
        use tokio::signal::unix::{signal, SignalKind};
        if let Ok(mut sigterm) = signal(SignalKind::terminate()) {
            sigterm.recv().await;
        } else {
            std::future::pending::<()>().await;
        }
    };

    #[cfg(not(unix))]
    let terminate = std::future::pending::<()>();

    tokio::select! {
        _ = ctrl_c => {},
        _ = terminate => {},
    }
}
