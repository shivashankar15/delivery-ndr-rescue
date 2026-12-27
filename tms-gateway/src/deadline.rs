use axum::http::{HeaderMap, StatusCode};
use std::future::Future;
use std::time::Duration;
use tokio::time::Instant;

use crate::errors::GatewayError;

pub const REQUEST_DEADLINE_HEADER: &str = "x-request-deadline-ms";

#[derive(Debug, Clone)]
pub struct RequestDeadline {
    deadline_at: Instant,
    total_budget: Duration,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct BudgetExceeded;

impl RequestDeadline {
    pub fn from_headers(
        headers: &HeaderMap,
        server_max_budget: Duration,
    ) -> Result<Self, GatewayError> {
        let now = Instant::now();
        let effective = match headers.get(REQUEST_DEADLINE_HEADER) {
            None => server_max_budget,
            Some(val) => {
                let raw = val.to_str().map_err(|_| {
                    GatewayError::validation(
                        StatusCode::BAD_REQUEST,
                        "INVALID_DEADLINE_HEADER",
                        "X-Request-Deadline-Ms must be valid ASCII",
                        None,
                        true,
                    )
                })?;
                let ms = raw.trim().parse::<u64>().map_err(|_| {
                    GatewayError::validation(
                        StatusCode::BAD_REQUEST,
                        "INVALID_DEADLINE_HEADER",
                        "X-Request-Deadline-Ms must be a positive integer",
                        None,
                        true,
                    )
                })?;
                if ms == 0 {
                    return Err(GatewayError::validation(
                        StatusCode::BAD_REQUEST,
                        "INVALID_DEADLINE_HEADER",
                        "X-Request-Deadline-Ms must be > 0",
                        None,
                        true,
                    ));
                }
                Duration::from_millis(ms).min(server_max_budget)
            }
        };

        Ok(Self {
            deadline_at: now + effective,
            total_budget: effective,
        })
    }

    pub fn from_duration(budget: Duration) -> Self {
        let now = Instant::now();
        Self {
            deadline_at: now + budget,
            total_budget: budget,
        }
    }

    pub fn deadline_at(&self) -> Instant {
        self.deadline_at
    }

    pub fn total_budget(&self) -> Duration {
        self.total_budget
    }

    pub fn remaining(&self) -> Duration {
        self.deadline_at.saturating_duration_since(Instant::now())
    }

    pub fn is_expired(&self) -> bool {
        Instant::now() >= self.deadline_at
    }

    pub fn bounded_attempt_timeout(&self, per_attempt_cap: Duration) -> Option<Duration> {
        let rem = self.remaining();
        if rem.is_zero() {
            None
        } else {
            Some(rem.min(per_attempt_cap))
        }
    }

    pub async fn run_with_budget<F, T>(
        &self,
        max_timeout: Duration,
        fut: F,
    ) -> Result<T, BudgetExceeded>
    where
        F: Future<Output = T>,
    {
        let Some(timeout) = self.bounded_attempt_timeout(max_timeout) else {
            return Err(BudgetExceeded);
        };
        tokio::time::timeout(timeout, fut)
            .await
            .map_err(|_| BudgetExceeded)
    }
}
