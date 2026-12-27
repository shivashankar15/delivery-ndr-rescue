use async_trait::async_trait;
use dashmap::DashMap;
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, VecDeque};
use std::path::PathBuf;
use std::sync::Arc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use tokio::sync::{Mutex, Notify};
use tokio::time::Instant;

use crate::config::Settings;
use crate::deadline::RequestDeadline;
use crate::metrics::PriorityLabel;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RequestPriority {
    High,
    Low,
}

impl RequestPriority {
    pub fn from_header(val: Option<&str>) -> Self {
        match val.map(str::trim).map(str::to_ascii_lowercase).as_deref() {
            Some("low") => Self::Low,
            _ => Self::High,
        }
    }

    pub fn as_metric_label(self) -> PriorityLabel {
        match self {
            Self::High => PriorityLabel::High,
            Self::Low => PriorityLabel::Low,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum RateLimitBlock {
    Cooldown { retry_after: Duration },
    StartupQuarantine { retry_after: Duration },
    Draining,
}

#[async_trait]
pub trait RateLimiter: Send + Sync {
    async fn acquire(
        &self,
        tenant_hash: &str,
        priority: RequestPriority,
        deadline: &RequestDeadline,
        shutdown_notify: &Notify,
    ) -> Result<Duration, RateLimitBlock>;

    async fn notify_rate_limited(&self, tenant_hash: &str, retry_after: Duration);

    async fn active_cooldown_tenants(&self) -> usize;

    async fn quarantine_remaining(&self) -> Option<Duration>;

    async fn is_ready(&self) -> bool;

    fn backend_name(&self) -> &'static str;

    async fn persist_snapshot(&self, clean_shutdown: bool) -> Result<(), String>;
}

#[derive(Debug, Default)]
struct TenantBucket {
    timestamps: VecDeque<Instant>,
    paused_until: Option<Instant>,
    last_seen: Option<Instant>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct PersistedTenantState {
    timestamp_ages_ms: Vec<u64>,
    paused_remaining_ms: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct RateLimitSnapshot {
    saved_at_unix_ms: u64,
    clean_shutdown: bool,
    tenants: HashMap<String, PersistedTenantState>,
}

pub struct InMemoryRateLimiter {
    rate_per_minute: usize,
    window: Duration,
    reserved_for_high: usize,
    idle_ttl: Duration,
    quarantine_until: Option<Instant>,
    state_path: Option<PathBuf>,
    buckets: DashMap<String, Arc<Mutex<TenantBucket>>>,
    snapshot_lock: Mutex<()>,
}

impl InMemoryRateLimiter {
    pub fn from_settings(settings: &Settings) -> Self {
        Self::new(
            settings.tms_rate_limit_per_minute,
            settings.tms_high_priority_reserved,
            Duration::from_secs(settings.startup_quarantine_seconds),
            Duration::from_secs(settings.rate_limit_idle_ttl_seconds),
            settings.rate_limit_state_path.clone(),
        )
    }

    pub fn new(
        rate_per_minute: u32,
        reserved_for_high: u32,
        startup_quarantine: Duration,
        idle_ttl: Duration,
        state_path: Option<PathBuf>,
    ) -> Self {
        let rate = usize::try_from(rate_per_minute.max(1)).unwrap_or(25);
        let reserved = usize::try_from(reserved_for_high)
            .unwrap_or(3)
            .min(rate.saturating_sub(1));
        let window = Duration::from_secs(60);
        let now_mono = Instant::now();
        let now_unix_ms = unix_now_ms();

        let buckets = DashMap::new();
        let mut quarantine_until = if startup_quarantine.is_zero() {
            None
        } else {
            Some(now_mono + startup_quarantine)
        };

        if let Some(ref path) = state_path {
            if let Some(snapshot) = read_snapshot(path) {
                if now_unix_ms >= snapshot.saved_at_unix_ms {
                    let elapsed_ms = now_unix_ms - snapshot.saved_at_unix_ms;
                    let mut retained_tenants = HashMap::new();
                    for (tenant_hash, tstate) in snapshot.tenants {
                        let mut bucket = TenantBucket {
                            last_seen: Some(now_mono),
                            ..Default::default()
                        };
                        let mut retained_ages = Vec::new();
                        for age_ms in tstate.timestamp_ages_ms {
                            let total_age = age_ms.saturating_add(elapsed_ms);
                            if total_age < window.as_millis() as u64 {
                                if let Some(ts) =
                                    now_mono.checked_sub(Duration::from_millis(total_age))
                                {
                                    bucket.timestamps.push_back(ts);
                                    retained_ages.push(total_age);
                                }
                            }
                        }
                        let retained_paused_ms = if tstate.paused_remaining_ms > elapsed_ms {
                            let rem = tstate.paused_remaining_ms - elapsed_ms;
                            bucket.paused_until = Some(now_mono + Duration::from_millis(rem));
                            rem
                        } else {
                            0
                        };
                        if !bucket.timestamps.is_empty() || bucket.paused_until.is_some() {
                            retained_tenants.insert(
                                tenant_hash.clone(),
                                PersistedTenantState {
                                    timestamp_ages_ms: retained_ages,
                                    paused_remaining_ms: retained_paused_ms,
                                },
                            );
                            buckets.insert(tenant_hash, Arc::new(Mutex::new(bucket)));
                        }
                    }

                    if snapshot.clean_shutdown {
                        quarantine_until = None;
                        // Mark disk snapshot dirty while keeping active cooldowns/windows intact
                        // so a crash shortly after reboot preserves 429 delays AND enforces quarantine.
                        let dirty = RateLimitSnapshot {
                            saved_at_unix_ms: now_unix_ms,
                            clean_shutdown: false,
                            tenants: retained_tenants,
                        };
                        let _ = write_snapshot_atomic(path, &dirty);
                    }
                }
            }
        }

        Self {
            rate_per_minute: rate,
            window,
            reserved_for_high: reserved,
            idle_ttl,
            quarantine_until,
            state_path,
            buckets,
            snapshot_lock: Mutex::new(()),
        }
    }

    fn get_or_create_bucket(&self, tenant_hash: &str) -> Arc<Mutex<TenantBucket>> {
        if let Some(existing) = self.buckets.get(tenant_hash) {
            return existing.clone();
        }
        self.buckets
            .entry(tenant_hash.to_string())
            .or_insert_with(|| Arc::new(Mutex::new(TenantBucket::default())))
            .clone()
    }

    fn evict_idle_buckets(&self, now: Instant) {
        let keys: Vec<String> = self.buckets.iter().map(|e| e.key().clone()).collect();
        for key in keys {
            if let Some(bucket_arc) = self.buckets.get(&key).map(|e| e.clone()) {
                if let Ok(guard) = bucket_arc.try_lock() {
                    let paused_active = guard.paused_until.is_some_and(|u| now < u);
                    let window_active = guard
                        .timestamps
                        .back()
                        .is_some_and(|ts| now.saturating_duration_since(*ts) < self.window);
                    let expired_idle = guard
                        .last_seen
                        .is_some_and(|ls| now.saturating_duration_since(ls) >= self.idle_ttl);
                    drop(guard);
                    if expired_idle && !paused_active && !window_active {
                        self.buckets.remove(&key);
                    }
                }
            }
        }
    }

    async fn build_snapshot(&self, clean_shutdown: bool) -> RateLimitSnapshot {
        let now_mono = Instant::now();
        let mut tenants = HashMap::new();
        let keys: Vec<String> = self.buckets.iter().map(|e| e.key().clone()).collect();
        for key in keys {
            if let Some(bucket_arc) = self.buckets.get(&key).map(|e| e.clone()) {
                let guard = bucket_arc.lock().await;
                let mut timestamp_ages_ms = Vec::new();
                for ts in &guard.timestamps {
                    let age = now_mono.saturating_duration_since(*ts);
                    if age < self.window {
                        timestamp_ages_ms.push(age.as_millis() as u64);
                    }
                }
                let paused_remaining_ms = guard
                    .paused_until
                    .and_then(|u| u.checked_duration_since(now_mono))
                    .map(|d| d.as_millis() as u64)
                    .unwrap_or(0);

                if !timestamp_ages_ms.is_empty() || paused_remaining_ms > 0 {
                    tenants.insert(
                        key,
                        PersistedTenantState {
                            timestamp_ages_ms,
                            paused_remaining_ms,
                        },
                    );
                }
            }
        }

        RateLimitSnapshot {
            saved_at_unix_ms: unix_now_ms(),
            clean_shutdown,
            tenants,
        }
    }
}

#[async_trait]
impl RateLimiter for InMemoryRateLimiter {
    async fn acquire(
        &self,
        tenant_hash: &str,
        priority: RequestPriority,
        deadline: &RequestDeadline,
        shutdown_notify: &Notify,
    ) -> Result<Duration, RateLimitBlock> {
        let started = Instant::now();

        if let Some(q_until) = self.quarantine_until {
            let now = Instant::now();
            if now < q_until {
                let q_rem = q_until.saturating_duration_since(now);
                // LOW priority background polling is rejected immediately during quarantine;
                // HIGH priority waits only if the remaining quarantine fits within caller budget.
                if priority == RequestPriority::Low
                    || q_rem + Duration::from_secs(1) >= deadline.remaining()
                {
                    return Err(RateLimitBlock::StartupQuarantine { retry_after: q_rem });
                }

                tokio::select! {
                    _ = shutdown_notify.notified() => return Err(RateLimitBlock::Draining),
                    _ = tokio::time::sleep(q_rem) => {}
                }
            }
        }

        let bucket = self.get_or_create_bucket(tenant_hash);

        loop {
            let now = Instant::now();
            self.evict_idle_buckets(now);

            let wait_for = {
                let mut guard = bucket.lock().await;
                guard.last_seen = Some(now);

                if let Some(until) = guard.paused_until {
                    if now < until {
                        until.saturating_duration_since(now)
                    } else {
                        guard.paused_until = None;
                        Duration::ZERO
                    }
                } else {
                    Duration::ZERO
                }
            };

            if !wait_for.is_zero() {
                if wait_for + Duration::from_millis(500) >= deadline.remaining() {
                    return Err(RateLimitBlock::Cooldown {
                        retry_after: wait_for,
                    });
                }
                tokio::select! {
                    _ = shutdown_notify.notified() => return Err(RateLimitBlock::Draining),
                    _ = tokio::time::sleep(wait_for) => continue,
                }
            }

            let slot_wait = {
                let mut guard = bucket.lock().await;
                guard.last_seen = Some(now);

                while let Some(&front) = guard.timestamps.front() {
                    if now.saturating_duration_since(front) >= self.window {
                        guard.timestamps.pop_front();
                    } else {
                        break;
                    }
                }

                let limit = match priority {
                    RequestPriority::High => self.rate_per_minute,
                    RequestPriority::Low => self
                        .rate_per_minute
                        .saturating_sub(self.reserved_for_high)
                        .max(1),
                };

                if guard.timestamps.len() < limit {
                    guard.timestamps.push_back(now);
                    return Ok(now.saturating_duration_since(started));
                }

                let oldest = guard.timestamps[0];
                let window_release = oldest + self.window;
                window_release
                    .saturating_duration_since(now)
                    .saturating_add(Duration::from_millis(10))
                    .max(Duration::from_millis(50))
            };

            if slot_wait + Duration::from_millis(500) >= deadline.remaining() {
                return Err(RateLimitBlock::Cooldown {
                    retry_after: slot_wait.max(Duration::from_secs(1)),
                });
            }

            tokio::select! {
                _ = shutdown_notify.notified() => return Err(RateLimitBlock::Draining),
                _ = tokio::time::sleep(slot_wait) => {}
            }
        }
    }

    async fn notify_rate_limited(&self, tenant_hash: &str, retry_after: Duration) {
        // Mandatory safety requirement: NEVER shorten upstream Retry-After values.
        let effective = retry_after.max(Duration::from_secs(1));
        let now = Instant::now();
        let target = now + effective;
        let bucket = self.get_or_create_bucket(tenant_hash);
        {
            let mut guard = bucket.lock().await;
            guard.last_seen = Some(now);
            guard.paused_until = Some(match guard.paused_until {
                Some(existing) if existing > target => existing,
                _ => target,
            });
        }

        if self.state_path.is_some() {
            let _ = self.persist_snapshot(false).await;
        }
    }

    async fn active_cooldown_tenants(&self) -> usize {
        let now = Instant::now();
        let mut count = 0;
        let keys: Vec<String> = self.buckets.iter().map(|e| e.key().clone()).collect();
        for key in keys {
            if let Some(bucket_arc) = self.buckets.get(&key).map(|e| e.clone()) {
                let guard = bucket_arc.lock().await;
                if guard.paused_until.is_some_and(|u| now < u) {
                    count += 1;
                }
            }
        }
        count
    }

    async fn quarantine_remaining(&self) -> Option<Duration> {
        let now = Instant::now();
        self.quarantine_until
            .and_then(|u| u.checked_duration_since(now))
            .filter(|d| !d.is_zero())
    }

    async fn is_ready(&self) -> bool {
        true
    }

    fn backend_name(&self) -> &'static str {
        if self.state_path.is_some() {
            "memory_with_file_snapshot"
        } else {
            "memory"
        }
    }

    async fn persist_snapshot(&self, clean_shutdown: bool) -> Result<(), String> {
        let Some(ref path) = self.state_path else {
            return Ok(());
        };
        let _lock = self.snapshot_lock.lock().await;
        let snapshot = self.build_snapshot(clean_shutdown).await;
        write_snapshot_atomic(path, &snapshot)
    }
}

fn unix_now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

fn read_snapshot(path: &PathBuf) -> Option<RateLimitSnapshot> {
    let raw = std::fs::read_to_string(path).ok()?;
    serde_json::from_str::<RateLimitSnapshot>(&raw).ok()
}

fn write_snapshot_atomic(path: &PathBuf, snapshot: &RateLimitSnapshot) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        if !parent.as_os_str().is_empty() {
            std::fs::create_dir_all(parent).map_err(|e| e.to_string())?;
        }
    }
    let payload = serde_json::to_string_pretty(snapshot).map_err(|e| e.to_string())?;
    let tmp = path.with_extension("tmp");
    std::fs::write(&tmp, payload).map_err(|e| e.to_string())?;
    std::fs::rename(&tmp, path).map_err(|e| e.to_string())?;
    Ok(())
}
