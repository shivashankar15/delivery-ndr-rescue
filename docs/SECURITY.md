# Security & Privacy Architecture

## 1. Authentication & Service-to-Service Trust
- **Ops Console (`/api/ops/*`):** Protected by `OPS_API_KEY` (`X-Ops-Key` or `Authorization: Bearer`) via `verify_ops_auth` using constant-time verification (`hmac.compare_digest`). Enforced mandatory when `APP_ENV=production`.
- **Internal Rust Gateway (`/internal/v1/*`):** Protected by `GATEWAY_SHARED_SECRET` (`X-Gateway-Token`) using `subtle::ConstantTimeEq` in Rust. Supports zero-downtime dual-secret rotation via `GATEWAY_SHARED_SECRET_NEXT`. Upstream `401`/`403` errors (`UPSTREAM_AUTH`) are isolated from gateway auth errors (`GATEWAY_AUTH`).
- **TMS Webhooks (`POST /api/webhooks/tms/ndr`):** Authenticated via `X-Webhook-Secret` (`hmac.compare_digest`); fails closed (`503`) in production if `TMS_WEBHOOK_SECRET` is missing.
- **Public Customer Chat (`/api/chat/*`):** Separated cleanly from `OPS_API_KEY` so customers never need admin tokens, while rate-limited per client IP via `SlidingWindowRateLimiter` (`429` + `Retry-After`) and disallowing per-request TMS key injection in production.
- **Evaluation Endpoints (`/api/eval/*`):** Controlled by `EVAL_ENDPOINTS_ENABLED`; disabled (`404`) and rejected by startup guardrails when `APP_ENV=production`.

## 2. PII & Secret Protection
- **Salted Phone Hashing:** Raw customer phone numbers are normalized to 10 digits and stored as SHA-256 digests (`hash_phone` + `PII_HASH_SALT`) in `shipments.customer_phone_hash` and `opt_outs.phone_hash`. UI tables display only masked identifiers (`******1521`).
- **Hashed AWB & Scrubbed Structured Logs:**
  - Rust `tms-gateway` hashes every AWB using SHA-256 (`LOG_HASH_SALT`) into `awb_hash` and never echoes request/response bodies or headers.
  - Python `PiiRedactingFormatter` (`backend/app/core/logging.py`) masks Indian phone numbers in freeform messages (`[PHONE_REDACTED]`), redacts sensitive keys (`phone`, `address`, `line1`, `landmark`, `tms_api_key`, `authorization`, `gemini_api_key`, `gateway_shared_secret`, `ops_api_key`, `tms_webhook_secret`, `token`, `secret`), and hashes `"awb"` values (`hash_awb`).
- **LLM Data Minimization:** `GeminiNluProvider` sanitizes text and never includes raw customer phone numbers, full addresses, or API credentials in prompts.

## 3. Operational Safety Controls
- **Zero Arbitrary AI Writes:** LLM JSON outputs select intents/slots only; `ConversationOrchestrator` enforces deterministic IST Sunday/3-day window validation, 6-digit TMS pincode checks, `BrandConfig.allowed_actions`, and explicit customer confirmation before enqueueing `TmsWriteOutbox`.
- **Permanent Opt-Out & Human Takeover:** `STOP` persists `Shipment.opted_out = True` and `OptOut` across restarts and syncs `opt-out` to TMS; active `human_takeover` strictly blocks automated AI replies at the backend layer.
- **No Unprotected Port Exposure:** `tms-gateway` binds strictly inside the `dellivery_internal` Docker bridge without publishing host ports.
