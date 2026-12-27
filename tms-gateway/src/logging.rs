use sha2::{Digest, Sha256};
use tracing_subscriber::EnvFilter;

pub fn init_tracing(log_level: &str) {
    let filter = EnvFilter::try_from_default_env()
        .unwrap_or_else(|_| EnvFilter::new(format!("tms_gateway={log_level},tower_http=warn")));
    let _ = tracing_subscriber::fmt()
        .json()
        .with_env_filter(filter)
        .with_current_span(false)
        .try_init();
}

pub fn hash_awb(salt: &str, awb: &str) -> String {
    let mut hasher = Sha256::new();
    hasher.update(salt.as_bytes());
    hasher.update(b":");
    hasher.update(awb.trim().as_bytes());
    let digest = hex::encode(hasher.finalize());
    digest[..16].to_string()
}

pub fn hash_tenant_key(api_key: &str) -> String {
    let mut hasher = Sha256::new();
    hasher.update(api_key.trim().as_bytes());
    hex::encode(hasher.finalize())
}

/// Normalize path templates so raw AWBs or pincodes never enter logs or metrics.
pub fn normalize_route_pattern(route: &str) -> &'static str {
    if route == "/healthz" {
        "/healthz"
    } else if route == "/readyz" {
        "/readyz"
    } else if route == "/metrics" {
        "/metrics"
    } else if route == "/internal/v1/upstream-status" {
        "/internal/v1/upstream-status"
    } else if route.starts_with("/internal/v1/ndr") {
        "/internal/v1/ndr"
    } else if route.starts_with("/internal/v1/pincodes/") {
        "/internal/v1/pincodes/:pincode"
    } else if route.starts_with("/internal/v1/shipments/") {
        if route.ends_with("/reattempt") {
            "/internal/v1/shipments/:awb/reattempt"
        } else if route.ends_with("/address") {
            "/internal/v1/shipments/:awb/address"
        } else if route.ends_with("/payment-mode") {
            "/internal/v1/shipments/:awb/payment-mode"
        } else if route.ends_with("/rto") {
            "/internal/v1/shipments/:awb/rto"
        } else if route.ends_with("/opt-out") {
            "/internal/v1/shipments/:awb/opt-out"
        } else {
            "/internal/v1/shipments/:awb"
        }
    } else {
        "/other"
    }
}

/// Redact bearer credentials, raw Dellivery-style AWBs (DLV...), and 10-digit Indian phone numbers.
pub fn scrub_sensitive(input: &str) -> String {
    let after_bearer = redact_bearer_tokens(input);
    let after_phones = redact_indian_phones(&after_bearer);
    redact_dlv_awbs(&after_phones)
}

fn redact_bearer_tokens(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let lower = s.to_ascii_lowercase();
    let bytes = s.as_bytes();
    let mut i = 0;
    while i < bytes.len() {
        if lower[i..].starts_with("bearer ") {
            out.push_str(&s[i..i + 7]);
            out.push_str("[REDACTED]");
            i += 7;
            while i < bytes.len() && !bytes[i].is_ascii_whitespace() && bytes[i] != b'"' {
                i += 1;
            }
        } else if let Some(ch) = s[i..].chars().next() {
            out.push(ch);
            i += ch.len_utf8();
        } else {
            break;
        }
    }
    out
}

fn redact_indian_phones(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let chars: Vec<char> = s.chars().collect();
    let mut i = 0;
    while i < chars.len() {
        // Check optional "+91" prefix
        if chars[i] == '+' && i + 12 < chars.len() && chars[i + 1] == '9' && chars[i + 2] == '1' {
            let mut j = i + 3;
            if j < chars.len() && (chars[j] == '-' || chars[j] == ' ') {
                j += 1;
            }
            if j + 9 < chars.len()
                && matches!(chars[j], '6'..='9')
                && chars[j..j + 10].iter().all(|c| c.is_ascii_digit())
                && (j + 10 == chars.len() || !chars[j + 10].is_ascii_digit())
            {
                out.push_str("[PHONE_REDACTED]");
                i = j + 10;
                continue;
            }
        }

        // Check standalone 10-digit Indian mobile number starting with 6-9
        let prev_is_digit = i > 0 && chars[i - 1].is_ascii_digit();
        if !prev_is_digit
            && i + 9 < chars.len()
            && matches!(chars[i], '6'..='9')
            && chars[i..i + 10].iter().all(|c| c.is_ascii_digit())
            && (i + 10 == chars.len() || !chars[i + 10].is_ascii_digit())
        {
            out.push_str("[PHONE_REDACTED]");
            i += 10;
            continue;
        }

        out.push(chars[i]);
        i += 1;
    }
    out
}

fn redact_dlv_awbs(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let chars: Vec<char> = s.chars().collect();
    let mut i = 0;
    while i < chars.len() {
        let prev_alnum = i > 0 && chars[i - 1].is_ascii_alphanumeric();
        if !prev_alnum
            && i + 6 < chars.len()
            && chars[i] == 'D'
            && chars[i + 1] == 'L'
            && chars[i + 2] == 'V'
            && chars[i + 3..i + 7]
                .iter()
                .all(|c| c.is_ascii_alphanumeric())
        {
            out.push_str("[AWB_REDACTED]");
            i += 3;
            while i < chars.len() && chars[i].is_ascii_alphanumeric() {
                i += 1;
            }
            continue;
        }
        out.push(chars[i]);
        i += 1;
    }
    out
}
