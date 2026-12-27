use dashmap::DashMap;
use std::fmt::Write as _;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Duration;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum RouteLabel {
    Healthz,
    Readyz,
    Metrics,
    UpstreamStatus,
    Ndr,
    ShipmentGet,
    PincodeCheck,
    Reattempt,
    AddressUpdate,
    PaymentMode,
    RtoConfirm,
    OptOut,
}

impl RouteLabel {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Healthz => "/healthz",
            Self::Readyz => "/readyz",
            Self::Metrics => "/metrics",
            Self::UpstreamStatus => "/internal/v1/upstream-status",
            Self::Ndr => "/internal/v1/ndr",
            Self::ShipmentGet => "/internal/v1/shipments/:awb",
            Self::PincodeCheck => "/internal/v1/pincodes/:pincode",
            Self::Reattempt => "/internal/v1/shipments/:awb/reattempt",
            Self::AddressUpdate => "/internal/v1/shipments/:awb/address",
            Self::PaymentMode => "/internal/v1/shipments/:awb/payment-mode",
            Self::RtoConfirm => "/internal/v1/shipments/:awb/rto",
            Self::OptOut => "/internal/v1/shipments/:awb/opt-out",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum HttpMethodLabel {
    Get,
    Post,
}

impl HttpMethodLabel {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Get => "GET",
            Self::Post => "POST",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum PriorityLabel {
    High,
    Low,
}

impl PriorityLabel {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::High => "high",
            Self::Low => "low",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum AuthScopeLabel {
    Gateway,
    Upstream,
}

impl AuthScopeLabel {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Gateway => "gateway",
            Self::Upstream => "upstream",
        }
    }
}

const DURATION_BUCKETS_SECS: [f64; 8] = [0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 5.0, 15.0];

#[derive(Debug)]
struct HistogramState {
    buckets: [AtomicU64; 8],
    count: AtomicU64,
    sum_micros: AtomicU64,
}

impl HistogramState {
    fn new() -> Self {
        Self {
            buckets: std::array::from_fn(|_| AtomicU64::new(0)),
            count: AtomicU64::new(0),
            sum_micros: AtomicU64::new(0),
        }
    }

    fn observe(&self, dur: Duration) {
        let secs = dur.as_secs_f64();
        let micros = dur.as_micros().min(u128::from(u64::MAX)) as u64;
        self.count.fetch_add(1, Ordering::Relaxed);
        self.sum_micros.fetch_add(micros, Ordering::Relaxed);
        for (idx, bound) in DURATION_BUCKETS_SECS.iter().enumerate() {
            if secs <= *bound {
                self.buckets[idx].fetch_add(1, Ordering::Relaxed);
            }
        }
    }
}

#[derive(Debug, Default)]
pub struct MetricsRegistry {
    requests: DashMap<
        (
            &'static str,
            &'static str,
            &'static str,
            &'static str,
            &'static str,
        ),
        u64,
    >,
    request_durations: DashMap<(&'static str, &'static str), HistogramState>,
    upstream_durations: DashMap<(&'static str, u16), HistogramState>,
    rate_limit_waits: DashMap<&'static str, HistogramState>,
    rate_limited_429: DashMap<&'static str, u64>,
    ambiguous_writes: DashMap<&'static str, u64>,
    auth_errors: DashMap<&'static str, u64>,
}

impl MetricsRegistry {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn record_request(
        &self,
        route: RouteLabel,
        method: HttpMethodLabel,
        status_code: u16,
        error_category: &'static str,
        priority: PriorityLabel,
        elapsed: Duration,
    ) {
        let status_class = match status_code {
            200..=299 => "2xx",
            400..=499 => "4xx",
            500..=599 => "5xx",
            _ => "other",
        };
        let key = (
            route.as_str(),
            method.as_str(),
            status_class,
            error_category,
            priority.as_str(),
        );
        self.requests
            .entry(key)
            .and_modify(|c| *c += 1)
            .or_insert(1);

        self.request_durations
            .entry((route.as_str(), priority.as_str()))
            .or_insert_with(HistogramState::new)
            .observe(elapsed);
    }

    pub fn record_upstream_attempt(
        &self,
        route: RouteLabel,
        upstream_status: u16,
        elapsed: Duration,
    ) {
        self.upstream_durations
            .entry((route.as_str(), upstream_status))
            .or_insert_with(HistogramState::new)
            .observe(elapsed);
    }

    pub fn record_rate_limit_wait(&self, priority: PriorityLabel, wait: Duration) {
        self.rate_limit_waits
            .entry(priority.as_str())
            .or_insert_with(HistogramState::new)
            .observe(wait);
    }

    pub fn record_rate_limited_429(&self, route: RouteLabel) {
        self.rate_limited_429
            .entry(route.as_str())
            .and_modify(|c| *c += 1)
            .or_insert(1);
    }

    pub fn record_ambiguous_write(&self, route: RouteLabel) {
        self.ambiguous_writes
            .entry(route.as_str())
            .and_modify(|c| *c += 1)
            .or_insert(1);
    }

    pub fn record_auth_error(&self, scope: AuthScopeLabel) {
        self.auth_errors
            .entry(scope.as_str())
            .and_modify(|c| *c += 1)
            .or_insert(1);
    }

    pub fn render_prometheus(&self) -> String {
        let mut out = String::with_capacity(2048);

        out.push_str("# HELP tms_gateway_requests_total Total gateway HTTP requests.\n");
        out.push_str("# TYPE tms_gateway_requests_total counter\n");
        let mut req_rows: Vec<_> = self
            .requests
            .iter()
            .map(|e| (*e.key(), *e.value()))
            .collect();
        req_rows.sort_by_key(|r| r.0);
        for ((route, method, status_class, error_category, priority), count) in req_rows {
            let _ = writeln!(
                out,
                "tms_gateway_requests_total{{route=\"{route}\",method=\"{method}\",status_class=\"{status_class}\",error_category=\"{error_category}\",priority=\"{priority}\"}} {count}"
            );
        }

        out.push_str("# HELP tms_gateway_rate_limited_429_total Total HTTP 429 rate-limit events by route.\n");
        out.push_str("# TYPE tms_gateway_rate_limited_429_total counter\n");
        let mut rl_rows: Vec<_> = self
            .rate_limited_429
            .iter()
            .map(|e| (*e.key(), *e.value()))
            .collect();
        rl_rows.sort_by_key(|r| r.0);
        for (route, count) in rl_rows {
            let _ = writeln!(
                out,
                "tms_gateway_rate_limited_429_total{{route=\"{route}\"}} {count}"
            );
        }

        out.push_str(
            "# HELP tms_gateway_ambiguous_writes_total Total ambiguous write outcomes by route.\n",
        );
        out.push_str("# TYPE tms_gateway_ambiguous_writes_total counter\n");
        let mut amb_rows: Vec<_> = self
            .ambiguous_writes
            .iter()
            .map(|e| (*e.key(), *e.value()))
            .collect();
        amb_rows.sort_by_key(|r| r.0);
        for (route, count) in amb_rows {
            let _ = writeln!(
                out,
                "tms_gateway_ambiguous_writes_total{{route=\"{route}\"}} {count}"
            );
        }

        out.push_str(
            "# HELP tms_gateway_auth_errors_total Authentication errors separated by scope.\n",
        );
        out.push_str("# TYPE tms_gateway_auth_errors_total counter\n");
        let mut auth_rows: Vec<_> = self
            .auth_errors
            .iter()
            .map(|e| (*e.key(), *e.value()))
            .collect();
        auth_rows.sort_by_key(|r| r.0);
        for (scope, count) in auth_rows {
            let _ = writeln!(
                out,
                "tms_gateway_auth_errors_total{{scope=\"{scope}\"}} {count}"
            );
        }

        out.push_str(
            "# HELP tms_gateway_request_duration_seconds End-to-end request duration seconds.\n",
        );
        out.push_str("# TYPE tms_gateway_request_duration_seconds histogram\n");
        let mut dur_keys: Vec<_> = self.request_durations.iter().map(|e| *e.key()).collect();
        dur_keys.sort();
        for (route, priority) in dur_keys {
            if let Some(hist) = self.request_durations.get(&(route, priority)) {
                write_histogram(
                    &mut out,
                    "tms_gateway_request_duration_seconds",
                    &format!("route=\"{route}\",priority=\"{priority}\""),
                    &hist,
                );
            }
        }

        out.push_str("# HELP tms_gateway_upstream_duration_seconds Upstream TMS HTTP attempt duration seconds.\n");
        out.push_str("# TYPE tms_gateway_upstream_duration_seconds histogram\n");
        let mut up_keys: Vec<_> = self.upstream_durations.iter().map(|e| *e.key()).collect();
        up_keys.sort();
        for (route, status) in up_keys {
            if let Some(hist) = self.upstream_durations.get(&(route, status)) {
                write_histogram(
                    &mut out,
                    "tms_gateway_upstream_duration_seconds",
                    &format!("route=\"{route}\",upstream_status=\"{status}\""),
                    &hist,
                );
            }
        }

        out.push_str("# HELP tms_gateway_rate_limit_wait_seconds Rate limiter acquire wait duration seconds.\n");
        out.push_str("# TYPE tms_gateway_rate_limit_wait_seconds histogram\n");
        let mut wait_keys: Vec<_> = self.rate_limit_waits.iter().map(|e| *e.key()).collect();
        wait_keys.sort();
        for priority in wait_keys {
            if let Some(hist) = self.rate_limit_waits.get(&priority) {
                write_histogram(
                    &mut out,
                    "tms_gateway_rate_limit_wait_seconds",
                    &format!("priority=\"{priority}\""),
                    &hist,
                );
            }
        }

        out
    }
}

fn write_histogram(out: &mut String, metric: &str, labels: &str, hist: &HistogramState) {
    let total_count = hist.count.load(Ordering::Relaxed);
    let sum_secs = (hist.sum_micros.load(Ordering::Relaxed) as f64) / 1_000_000.0;
    for (idx, bound) in DURATION_BUCKETS_SECS.iter().enumerate() {
        let bucket_count = hist.buckets[idx].load(Ordering::Relaxed);
        let _ = writeln!(
            out,
            "{metric}_bucket{{{labels},le=\"{bound}\"}} {bucket_count}"
        );
    }
    let _ = writeln!(out, "{metric}_bucket{{{labels},le=\"+Inf\"}} {total_count}");
    let _ = writeln!(out, "{metric}_sum{{{labels}}} {sum_secs:.6}");
    let _ = writeln!(out, "{metric}_count{{{labels}}} {total_count}");
}
