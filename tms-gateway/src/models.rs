use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct TmsCustomer {
    pub name: Option<String>,
    pub phone: Option<String>,
    pub preferred_language: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct TmsAddress {
    pub line1: Option<String>,
    pub landmark: Option<String>,
    pub city: Option<String>,
    pub pincode: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct TmsItem {
    pub sku: Option<String>,
    pub name: String,
    #[serde(default = "default_qty")]
    pub qty: u32,
}

fn default_qty() -> u32 {
    1
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct TmsNdrRecord {
    pub ndr_id: String,
    pub awb: String,
    pub brand: String,
    pub reason_code: String,
    #[serde(default)]
    pub courier_remark: String,
    #[serde(default = "default_qty")]
    pub attempt_no: u32,
    pub attempted_at: String,
    pub payment_mode: String,
    #[serde(default)]
    pub cod_amount: f64,
    pub customer: TmsCustomer,
    pub address: TmsAddress,
    #[serde(default)]
    pub items: Vec<TmsItem>,
    #[serde(default = "default_open_status")]
    pub status: String,
}

fn default_open_status() -> String {
    "open".to_string()
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct TmsNdrPage {
    #[serde(default)]
    pub data: Vec<TmsNdrRecord>,
    #[serde(default = "default_qty")]
    pub page: u32,
    #[serde(default = "default_per_page")]
    pub per_page: u32,
    #[serde(default)]
    pub total: u64,
    pub next_page: Option<u32>,
}

fn default_per_page() -> u32 {
    50
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct TmsNextAttempt {
    pub date: String,
    pub slot: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct TmsTimelineEvent {
    pub at: String,
    pub event: String,
    pub detail: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct TmsShipment {
    pub awb: String,
    #[serde(default)]
    pub brand: String,
    pub status: String,
    pub payment_mode: String,
    #[serde(default)]
    pub cod_amount: f64,
    pub address: TmsAddress,
    pub next_attempt: Option<TmsNextAttempt>,
    pub payment_link: Option<String>,
    #[serde(default)]
    pub opted_out: bool,
    #[serde(default)]
    pub timeline: Vec<TmsTimelineEvent>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct TmsPincodeResult {
    pub pincode: String,
    #[serde(default)]
    pub valid: bool,
    #[serde(default)]
    pub serviceable: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ReattemptRequest {
    pub date: String,
    pub slot: String,
    #[serde(default)]
    pub note: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AddressUpdateRequest {
    pub line1: String,
    #[serde(default)]
    pub landmark: String,
    #[serde(default)]
    pub city: String,
    pub pincode: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PaymentModeRequest {
    #[serde(default = "default_prepaid")]
    pub mode: String,
}

fn default_prepaid() -> String {
    "prepaid".to_string()
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RtoConfirmRequest {
    pub reason: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct OptOutRequest {}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HealthResponse {
    pub status: &'static str,
    pub service: &'static str,
    pub version: &'static str,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ReadyResponse {
    pub status: &'static str,
    pub draining: bool,
    pub rate_limiter_backend: &'static str,
    pub startup_quarantine_active: bool,
    pub startup_quarantine_remaining_seconds: u64,
    pub upstream_tms_status: &'static str,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UpstreamStatusResponse {
    pub upstream_tms_status: &'static str,
    pub consecutive_upstream_5xx: u64,
    pub last_upstream_status: Option<u16>,
    pub last_upstream_event_at: Option<String>,
    pub active_429_cooldown_tenants: usize,
    pub startup_quarantine_active: bool,
    pub startup_quarantine_remaining_seconds: u64,
}
