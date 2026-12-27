use secrecy::{ExposeSecret, SecretString};
use std::env;
use std::path::PathBuf;
use std::time::Duration;

const DEV_HASH_SALT_DEFAULT: &str = "dev-only-change-in-production";

#[derive(Debug, Clone)]
pub struct Settings {
    pub app_env: String,
    pub host: String,
    pub port: u16,
    pub log_level: String,
    pub gateway_shared_secret: SecretString,
    pub gateway_shared_secret_next: Option<SecretString>,
    pub log_hash_salt: SecretString,
    pub tms_base_url: String,
    pub tms_rate_limit_per_minute: u32,
    pub tms_high_priority_reserved: u32,
    pub startup_quarantine_seconds: u64,
    pub rate_limit_state_path: Option<PathBuf>,
    pub rate_limit_idle_ttl_seconds: u64,
    pub tms_connect_timeout_ms: u64,
    pub tms_read_timeout_ms: u64,
    pub tms_write_timeout_ms: u64,
    pub gateway_read_deadline_ms: u64,
    pub gateway_write_deadline_ms: u64,
    pub tms_read_max_retries: u32,
    pub write_retry_on_429: bool,
    pub shutdown_grace_seconds: u64,
    pub allow_insecure_upstream_in_prod: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ConfigError(pub String);

impl std::fmt::Display for ConfigError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "Configuration error: {}", self.0)
    }
}

impl std::error::Error for ConfigError {}

impl Settings {
    pub fn from_env() -> Result<Self, ConfigError> {
        Self::from_lookup(|k| env::var(k).ok())
    }

    pub fn from_lookup<F>(lookup: F) -> Result<Self, ConfigError>
    where
        F: Fn(&str) -> Option<String>,
    {
        let app_env = lookup("APP_ENV")
            .unwrap_or_else(|| "development".to_string())
            .trim()
            .to_string();
        let host = lookup("HOST")
            .unwrap_or_else(|| "0.0.0.0".to_string())
            .trim()
            .to_string();
        let port = parse_u16(&lookup, "PORT", 8080)?;
        let log_level = lookup("LOG_LEVEL")
            .unwrap_or_else(|| "INFO".to_string())
            .trim()
            .to_string();

        let primary_secret = lookup("GATEWAY_SHARED_SECRET")
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .ok_or_else(|| ConfigError("GATEWAY_SHARED_SECRET must be set and non-empty".into()))?;

        let next_secret = lookup("GATEWAY_SHARED_SECRET_NEXT")
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .map(SecretString::new);

        let log_hash_salt = lookup("LOG_HASH_SALT")
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| {
                if app_env.eq_ignore_ascii_case("production") {
                    String::new()
                } else {
                    DEV_HASH_SALT_DEFAULT.to_string()
                }
            });

        let tms_base_url = lookup("TMS_BASE_URL")
            .unwrap_or_else(|| "https://d2fx6o52qv8n2b.cloudfront.net".to_string())
            .trim()
            .trim_end_matches('/')
            .to_string();

        let rate_limit_state_path = lookup("RATE_LIMIT_STATE_PATH")
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .map(PathBuf::from);

        let settings = Self {
            app_env,
            host,
            port,
            log_level,
            gateway_shared_secret: SecretString::new(primary_secret),
            gateway_shared_secret_next: next_secret,
            log_hash_salt: SecretString::new(log_hash_salt),
            tms_base_url,
            tms_rate_limit_per_minute: parse_u32(&lookup, "TMS_RATE_LIMIT_PER_MINUTE", 25)?,
            tms_high_priority_reserved: parse_u32(&lookup, "TMS_HIGH_PRIORITY_RESERVED", 3)?,
            startup_quarantine_seconds: parse_u64(&lookup, "STARTUP_QUARANTINE_SECONDS", 60)?,
            rate_limit_state_path,
            rate_limit_idle_ttl_seconds: parse_u64(&lookup, "RATE_LIMIT_IDLE_TTL_SECONDS", 300)?,
            tms_connect_timeout_ms: parse_u64(&lookup, "TMS_CONNECT_TIMEOUT_MS", 2000)?,
            tms_read_timeout_ms: parse_u64(&lookup, "TMS_READ_TIMEOUT_MS", 8000)?,
            tms_write_timeout_ms: parse_u64(&lookup, "TMS_WRITE_TIMEOUT_MS", 10000)?,
            gateway_read_deadline_ms: parse_u64(&lookup, "GATEWAY_READ_DEADLINE_MS", 25000)?,
            gateway_write_deadline_ms: parse_u64(&lookup, "GATEWAY_WRITE_DEADLINE_MS", 15000)?,
            tms_read_max_retries: parse_u32(&lookup, "TMS_READ_MAX_RETRIES", 2)?,
            // Mandatory safety default: WRITE_RETRY_ON_429 must be disabled by default.
            write_retry_on_429: parse_bool(&lookup, "WRITE_RETRY_ON_429", false)?,
            shutdown_grace_seconds: parse_u64(&lookup, "SHUTDOWN_GRACE_SECONDS", 12)?,
            allow_insecure_upstream_in_prod: parse_bool(
                &lookup,
                "ALLOW_INSECURE_UPSTREAM_IN_PROD",
                false,
            )?,
        };

        settings.validate()?;
        Ok(settings)
    }

    pub fn validate(&self) -> Result<(), ConfigError> {
        if self.port == 0 {
            return Err(ConfigError("PORT must be >= 1".into()));
        }
        if self.tms_rate_limit_per_minute == 0 || self.tms_rate_limit_per_minute > 30 {
            return Err(ConfigError(
                "TMS_RATE_LIMIT_PER_MINUTE must be between 1 and 30".into(),
            ));
        }
        if self.tms_high_priority_reserved >= self.tms_rate_limit_per_minute {
            return Err(ConfigError(
                "TMS_HIGH_PRIORITY_RESERVED must be < TMS_RATE_LIMIT_PER_MINUTE".into(),
            ));
        }
        if self.startup_quarantine_seconds > 300 {
            return Err(ConfigError(
                "STARTUP_QUARANTINE_SECONDS must be <= 300".into(),
            ));
        }
        if self.rate_limit_idle_ttl_seconds < 60 {
            return Err(ConfigError(
                "RATE_LIMIT_IDLE_TTL_SECONDS must be >= 60".into(),
            ));
        }
        if self.tms_connect_timeout_ms == 0
            || self.tms_read_timeout_ms == 0
            || self.tms_write_timeout_ms == 0
        {
            return Err(ConfigError("Upstream timeout values must be > 0".into()));
        }
        if self.gateway_read_deadline_ms <= self.tms_read_timeout_ms
            || self.gateway_read_deadline_ms <= self.tms_connect_timeout_ms
        {
            return Err(ConfigError(
                "GATEWAY_READ_DEADLINE_MS must exceed TMS_READ_TIMEOUT_MS and TMS_CONNECT_TIMEOUT_MS"
                    .into(),
            ));
        }
        if self.gateway_write_deadline_ms <= self.tms_write_timeout_ms
            || self.gateway_write_deadline_ms <= self.tms_connect_timeout_ms
        {
            return Err(ConfigError(
                "GATEWAY_WRITE_DEADLINE_MS must exceed TMS_WRITE_TIMEOUT_MS and TMS_CONNECT_TIMEOUT_MS"
                    .into(),
            ));
        }
        if self.tms_read_max_retries > 5 {
            return Err(ConfigError("TMS_READ_MAX_RETRIES must be <= 5".into()));
        }
        if self.shutdown_grace_seconds == 0 {
            return Err(ConfigError("SHUTDOWN_GRACE_SECONDS must be >= 1".into()));
        }
        if self.shutdown_grace_seconds.saturating_mul(1000) > self.gateway_write_deadline_ms {
            return Err(ConfigError(
                "SHUTDOWN_GRACE_SECONDS must not exceed GATEWAY_WRITE_DEADLINE_MS".into(),
            ));
        }

        let parsed_url = reqwest::Url::parse(&self.tms_base_url)
            .map_err(|_| ConfigError("TMS_BASE_URL must be a valid HTTP/HTTPS URL".into()))?;
        if parsed_url.scheme() != "http" && parsed_url.scheme() != "https" {
            return Err(ConfigError(
                "TMS_BASE_URL scheme must be http or https".into(),
            ));
        }
        if parsed_url.host_str().is_none() {
            return Err(ConfigError("TMS_BASE_URL must include a host".into()));
        }

        if self.app_env.eq_ignore_ascii_case("production") {
            let primary = self.gateway_shared_secret.expose_secret();
            if primary.len() < 16 || primary.contains("dev-only") || primary == "changeme" {
                return Err(ConfigError(
                    "GATEWAY_SHARED_SECRET must be a strong >=16-char secret in production".into(),
                ));
            }
            if let Some(ref next) = self.gateway_shared_secret_next {
                let n = next.expose_secret();
                if n.len() < 16 || n.contains("dev-only") || n == "changeme" {
                    return Err(ConfigError(
                        "GATEWAY_SHARED_SECRET_NEXT must be >=16 chars in production".into(),
                    ));
                }
            }
            let salt = self.log_hash_salt.expose_secret();
            if salt.is_empty() || salt == DEV_HASH_SALT_DEFAULT || salt.len() < 12 {
                return Err(ConfigError(
                    "LOG_HASH_SALT must be explicitly set (>=12 chars) in production".into(),
                ));
            }
            if parsed_url.scheme() != "https" && !self.allow_insecure_upstream_in_prod {
                return Err(ConfigError(
                    "TMS_BASE_URL must use https in production".into(),
                ));
            }
        } else if self.log_hash_salt.expose_secret().is_empty() {
            return Err(ConfigError("LOG_HASH_SALT cannot be empty".into()));
        }

        Ok(())
    }

    pub fn tms_connect_timeout(&self) -> Duration {
        Duration::from_millis(self.tms_connect_timeout_ms)
    }

    pub fn tms_read_timeout(&self) -> Duration {
        Duration::from_millis(self.tms_read_timeout_ms)
    }

    pub fn tms_write_timeout(&self) -> Duration {
        Duration::from_millis(self.tms_write_timeout_ms)
    }

    pub fn gateway_read_deadline(&self) -> Duration {
        Duration::from_millis(self.gateway_read_deadline_ms)
    }

    pub fn gateway_write_deadline(&self) -> Duration {
        Duration::from_millis(self.gateway_write_deadline_ms)
    }

    pub fn shutdown_grace(&self) -> Duration {
        Duration::from_secs(self.shutdown_grace_seconds)
    }
}

fn parse_u16<F>(lookup: &F, key: &str, default: u16) -> Result<u16, ConfigError>
where
    F: Fn(&str) -> Option<String>,
{
    match lookup(key)
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
    {
        Some(raw) => raw
            .parse::<u16>()
            .map_err(|_| ConfigError(format!("{key} must be a valid integer"))),
        None => Ok(default),
    }
}

fn parse_u32<F>(lookup: &F, key: &str, default: u32) -> Result<u32, ConfigError>
where
    F: Fn(&str) -> Option<String>,
{
    match lookup(key)
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
    {
        Some(raw) => raw
            .parse::<u32>()
            .map_err(|_| ConfigError(format!("{key} must be a valid integer"))),
        None => Ok(default),
    }
}

fn parse_u64<F>(lookup: &F, key: &str, default: u64) -> Result<u64, ConfigError>
where
    F: Fn(&str) -> Option<String>,
{
    match lookup(key)
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
    {
        Some(raw) => raw
            .parse::<u64>()
            .map_err(|_| ConfigError(format!("{key} must be a valid integer"))),
        None => Ok(default),
    }
}

fn parse_bool<F>(lookup: &F, key: &str, default: bool) -> Result<bool, ConfigError>
where
    F: Fn(&str) -> Option<String>,
{
    match lookup(key)
        .map(|s| s.trim().to_ascii_lowercase())
        .filter(|s| !s.is_empty())
    {
        Some(ref s) if matches!(s.as_str(), "1" | "true" | "yes" | "on") => Ok(true),
        Some(ref s) if matches!(s.as_str(), "0" | "false" | "no" | "off") => Ok(false),
        Some(_) => Err(ConfigError(format!("{key} must be a boolean"))),
        None => Ok(default),
    }
}
