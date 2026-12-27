# Dellivery NDR Rescue Agent

Enterprise-grade hybrid **Python FastAPI + Rust Axum + Next.js 15 + PostgreSQL 16** AI-powered Non-Delivery Report (NDR) Rescue Agent and Operations Command Center built for Dellivery's last-mile D2C logistics operations.

> **Verification Transparency Note:** All automated tests across Rust (`15/15` mocked upstream + release build), Python (`53/53` SQLite unit/integration tests + `1/1` live PostgreSQL 16 migration/locking verification + `1/1` live CloudFront TMS sandbox verification), Frontend (`8/8` Node tests including proxy auth & secret isolation, `tsc --noEmit`, Next.js production build), `300/300` fallback-NLU simulated-TMS benchmark, and live 4-container Docker Compose E2E (`backend -> tms-gateway -> CloudFront -> PostgreSQL 16`) passed locally. Live cloud `GEMINI_API_KEY` inference and a live merchant pilot remain unverified (`GEMINI_API_KEY` is not configured in this environment).

### Documentation Index
- [Root Architecture Overview](ARCHITECTURE.md) · [Architecture Details](docs/architecture.md) · [Hybrid Rust Gateway Architecture](docs/architecture/rust-hybrid-architecture.md) · [ADRs](docs/architecture/rust-architecture-decisions.md)
- [API Reference](docs/API.md) · [Rust Gateway Internal Contracts](docs/architecture/rust-gateway-api-contracts.md) · [Migration Plan](docs/architecture/rust-migration-plan.md)
- [Deployment Guide](docs/DEPLOYMENT.md) · [Testing & Verification Report](docs/TESTING.md) · [Security Architecture](docs/SECURITY.md)
- [Final Implementation Audit](docs/FINAL_IMPLEMENTATION_AUDIT.md) · [Final Submission Report](docs/FINAL_SUBMISSION_REPORT.md)
- [Discovery Report](docs/discovery.md) · [300-Case Evaluation Report](docs/evaluation-report.md) · [5-Minute Demo Script](docs/demo-script.md) · [FDE Technical Walkthrough](docs/fde-walkthrough.md)

---

## 1. Project Overview
Dellivery NDR Rescue automates multilingual customer outreach after failed Cash-on-Delivery (COD) attempts, validates delivery fixes against strict deterministic policies, executes idempotent TMS write-backs through an isolated Rust outbound gateway (`tms-gateway`), and equips operations staff with a unified Next.js command center and real-time human takeover.

## 2. Business Context & Pilot Targets
- **~18%** of COD shipments fail on first delivery attempt (~35% manual NDR outreach coverage at baseline, ~31% RTO costing **INR 150–200** per RTO).
- **Target Metrics (Pilot Goals, Not Achieved Pilot Claims):** RTO rate `< 24%`, re-attempt success `> 70%`, outreach `< 30 min`, median resolution `< 2 hours`, AI + messaging cost `< INR 10` per rescued shipment.

## 3. System Architecture

```mermaid
flowchart LR
    UI["Next.js 15 Console & Web Chat<br/>(Port 3000)"]
    PyAPI["Python FastAPI Backend (Port 8000)<br/>- /api/ops/*, /api/chat/*, /api/webhooks/*, /api/eval/*<br/>- ConversationOrchestrator (12 states) & BrandConfig<br/>- Gemini / Deterministic Fallback NLU<br/>- OutboxService, OutboxRetryWorker, NdrPoller, ReminderWorker"]
    DB[("PostgreSQL 16 (Host 5433 / Internal 5432)<br/>or SQLite (Unit Tests)<br/>9 Tables + Alembic Migrations")]
    RustGW["Rust TMS Gateway (Axum, Internal Port 8080)<br/>- Dual-Secret Auth & Bounded Deadlines<br/>- Per-Tenant Priority Rate Limiter (25 rpm) + Startup Quarantine<br/>- Zero 5xx Write Retries; Pre-Send vs Ambiguous Errors<br/>- Hashed-AWB Tracing & Prometheus /metrics"]
    TMS["Dellivery TMS Sandbox / API<br/>(30 req/min/key, 429 Retry-After, random 5xx)"]

    UI <-->|"HTTP / JSON"| PyAPI
    PyAPI <-->|"SQLAlchemy 2.x + FOR UPDATE SKIP LOCKED"| DB
    PyAPI <-->|"TMS_GATEWAY_MODE=rust<br/>Internal HTTP + X-Gateway-Token<br/>+ X-TMS-API-Key + Idempotency-Key"| RustGW
    PyAPI -.->|"TMS_GATEWAY_MODE=python<br/>(Fallback Direct HTTPX)"| TMS
    RustGW <-->|"HTTPS Bearer + Idempotency-Key"| TMS
```

## 4. Python vs. Rust Ownership Matrix

| Component | Owned Responsibilities |
|---|---|
| **Python FastAPI (`backend/`)** | Conversation orchestration, Gemini JSON + deterministic fallback NLU, policy & IST date/pincode checks, BrandConfig enforcement, SQLAlchemy/Alembic persistence, deterministic UUIDv5 `Idempotency-Key` generation, per-AWB lock & `OutboxService`, periodic `OutboxRetryWorker` (`SELECT ... FOR UPDATE SKIP LOCKED`), `NdrPoller`, `ReminderWorker`, `/api/webhooks/tms/ndr`, `/api/chat/*`, `/api/ops/*`, and `/api/eval/*`. |
| **Rust TMS Gateway (`tms-gateway/`)** | Dedicated outbound TMS HTTP gateway (`Axum`/`Tokio`/`Reqwest`); constant-time dual-secret auth (`X-Gateway-Token`), per-tenant priority rate limiting (`25 rpm`, `HIGH`/`LOW`), `60s` startup quarantine / snapshot persistence, unshortened `429 Retry-After` cooldowns, bounded request deadlines, graceful shutdown (`12s`), zero blind `5xx` write retries, `UPSTREAM_AUTH` (`401`/`403`) separation, salted AWB-hashed JSON tracing, and `/metrics`. |
| **Next.js (`frontend/`)** | Operations Command Center (`/`, `/shipments`, `/shipments/[awb]`, `/conversations`, `/conversations/[id]`, `/brands`) and public customer web chat (`/chat`). |

## 5. Key Implemented Capabilities
- **Five Multilingual NDR Flows:** `CUSTOMER_NOT_REACHABLE`, `ADDRESS_ISSUE`, `FUTURE_DELIVERY_REQUESTED`, `CUSTOMER_REFUSED`, and `COD_NOT_READY` across **English, Hindi, Hinglish, and Tamil** (including Roman Tamil and mid-flow mind-change handling).
- **Discovery Channels:** Both paginated `NdrPoller` (`GET /v1/ndr?status=open`) and idempotent `POST /api/webhooks/tms/ndr` (`X-Webhook-Secret` verified, duplicate & opt-out safe, optional auto-outreach).
- **Durable Outbox & Periodic Retry:** Pre-send gateway errors and `429` defer `PENDING` writes cleanly without consuming the mutation retry budget; `OutboxRetryWorker` executes due retries (`next_retry_at <= now`) using the exact saved `Idempotency-Key` and PostgreSQL `FOR UPDATE SKIP LOCKED`.
- **Safety & Privacy Guardrails:** Instant `STOP` opt-out suppression, polite abuse closure (`0` TMS writes), no-discount/no-refund enforcement, per-brand `allowed_actions` & reminder overrides (never overriding mandatory safety), human takeover AI suppression, automatic PII scrubbing before LLM calls, and hashed AWBs in both Rust and Python structured logs.

## 6. Quick Start (Docker Compose — Hybrid Rust + Postgres Stack)

```powershell
Copy-Item .env.example .env
# In .env, configure GATEWAY_SHARED_SECRET (16+ random chars) and optional TMS_API_KEY / OPS_API_KEY
docker compose up -d --build
```
- **PostgreSQL 16** listens on host port **`5433`** -> container port `5432` (avoids conflicting with host port `5432`).
- **`tms-gateway`** runs strictly on internal bridge `dellivery_internal:8080` (no public host port exposed).
- **`backend`** exposes **`http://localhost:8000`** (`TMS_GATEWAY_MODE=rust`), waiting on healthy `db` and `tms-gateway`.
- **`frontend`** exposes **`http://localhost:3000`**, waiting on healthy `backend`.
- **Python-Only Mode (no Rust container):** set `TMS_GATEWAY_MODE=python` and run `docker compose up -d db backend frontend --build`.

## 7. Local Development & Verification Commands

Copy `.env.example` to `.env` cleanly using PowerShell (`Copy-Item .env.example .env`) — [`.env.example`](.env.example) documents all required local/production keys.

```powershell
# Rust Gateway (requires MSVC/vcvars64 on Windows or Linux Rust 1.88+)
cd tms-gateway
cargo fmt --check
cargo clippy --all-targets --offline -- -D warnings
cargo test --offline
cargo build --release --offline

# Python Backend (SQLite unit/integration suite)
cd ..\backend
.\.venv\Scripts\python.exe -m pytest tests -q

# Live PostgreSQL 16 Migrations + Concurrency Verification
$env:DATABASE_URL="postgresql+asyncpg://dellivery:dellivery@localhost:5433/dellivery_ndr_test"
.\.venv\Scripts\alembic.exe upgrade head
$env:RUN_POSTGRES_TESTS="1"; $env:POSTGRES_TEST_URL=$env:DATABASE_URL
.\.venv\Scripts\python.exe -m pytest tests\test_postgres_verification.py -v

# Live CloudFront TMS Sandbox Verification (network required)
$env:RUN_SANDBOX_TESTS="1"
.\.venv\Scripts\python.exe -m pytest tests\test_sandbox_integration.py -v

# 300-Case Evaluation Benchmark (Fallback NLU + In-Memory Sandbox TMS)
$env:LLM_PROVIDER="fallback"
.\.venv\Scripts\python.exe -m app.evaluation.runner --dataset <path-to-sample_conversations.jsonl> --report eval_report.json

# Frontend Tests, Typecheck & Production Build
cd ..\frontend
npm test
npm run typecheck
npm run build
```

## 8. Demo & Authentication Instructions
- **No Hardcoded User Login / Password:** There is no username/password login screen and no hardcoded demo credentials in the repository.
- **Operations Console (`/`, `/shipments`, `/conversations`, `/brands`):** Browser clients issue same-origin requests to `/api/ops/*` via the Next.js server-side proxy ([`frontend/lib/server-proxy.ts`](frontend/lib/server-proxy.ts)), which injects server-only `OPS_API_KEY` as `X-Ops-Key` without exposing secrets in client JavaScript (`NEXT_PUBLIC_OPS_API_KEY` is prohibited). When calling backend `/api/ops/*` directly in `APP_ENV=production`, include `X-Ops-Key: <OPS_API_KEY>` (or `Authorization: Bearer <OPS_API_KEY>`). In `APP_ENV=development` with `OPS_API_KEY` empty, `/api/ops/*` allows local testing without a header.
- **Public Customer Chat (`/chat`):** Unauthenticated customer-facing interface routed via `/api/chat/*` (rate-limited per IP, never sends `OPS_API_KEY`).
- **Sandbox Tenant Keys:** Create isolated Dellivery TMS sandbox credentials dynamically via `python scripts/create_sandbox_tenant.py --name my-pilot` and store in `.env` (`TMS_API_KEY`).

## 9. Feature Status

| Capability | Status | Details & Evidence |
|---|---|---|
| **5 Multilingual NDR Flows (`en`, `hi`, `hinglish`, `ta`)** | **Implemented** | Reattempt scheduling (IST Sunday/3-day checks), address/landmark/6-digit pincode updates, prepaid payment switch, RTO cancellation, mid-flow intent switching; verified via unit tests & `300/300` fallback evaluation. |
| **Hybrid Python/Rust TMS Integration** | **Implemented** | All 8 endpoints routed through `tms-gateway` (`TMS_GATEWAY_MODE=rust`) with dual-secret auth (`X-Gateway-Token`), `25 rpm` priority rate limit, `60s` startup quarantine, `429 Retry-After`, zero `5xx` write retries, `UPSTREAM_AUTH` (`401`/`403`) separation. |
| **Durable Outbox & Periodic Retry Worker** | **Implemented** | Deterministic `UUIDv5` `Idempotency-Key`, per-AWB async locks, PostgreSQL `SELECT ... FOR UPDATE SKIP LOCKED`, `OutboxRetryWorker` respecting `next_retry_at`, crash/stale `IN_FLIGHT` recovery. |
| **NDR Polling, Webhooks & Human Takeover** | **Implemented** | Paginated `NdrPoller` cursor recovery, `POST /api/webhooks/tms/ndr` (`X-Webhook-Secret`), one-time `ReminderWorker`, `BrandConfig` constraints, backend-enforced human takeover/release. |
| **Operations Console & Public `/chat`** | **Implemented** | Next.js 15 console (KPI metrics, filterable queue, timeline, takeover, brands) + same-origin BFF proxy (`/api/ops/*`, `/api/chat/*`) + Docker Compose stack. |
| **Live Gemini Cloud NLU** | **Partial** | `GeminiNluProvider` implemented and verified with PII-scrubbed mocked unit tests; live cloud inference awaits `GEMINI_API_KEY` configuration. |
| **WhatsApp Business / SMS Carrier Delivery** | **Unavailable** | Out of challenge scope; customer outreach runs over web `/chat` and `/api/eval/*` (pluggable channel abstraction ready). |
| **Multi-Replica Shared Gateway Rate Limit (Redis)** | **Unavailable** | Designed in ADRs (`Phase E`) as a future multi-replica upgrade; current release runs single-replica `tms-gateway` with persistent file snapshots. |

## 10. AI Usage Log
- **Configured Model:** `GEMINI_MODEL=gemini-2.5-flash` via official `google-genai` SDK (`GeminiNluProvider` in [`backend/app/agents/provider.py`](backend/app/agents/provider.py)).
- **AI Use Cases & Prompt Design:** Single-turn structured JSON intent classification and slot extraction (`NluTurnOutput`: `detected_language`, `intent`, slots for `day_offset`/`requested_date_iso`/`slot`/`line1`/`landmark`/`pincode`/`reason`) given conversation state, missing fields, valid IST dates, and the last 6 messages. Customer mobile numbers are scrubbed via `scrub_pii_text` before prompts are built, and prompts explicitly prohibit refunds, discounts, or free-delivery promises.
- **Deterministic Safety & Fallback Behavior:**
  - `STOP` opt-outs, abusive messages, and discount/refund requests are intercepted **deterministically before calling the LLM**.
  - High-confidence deterministic parses (`>= 0.9`) bypass unnecessary LLM calls.
  - Whenever `LLM_PROVIDER=fallback`, `GEMINI_API_KEY` is unset, or Gemini raises an error / returns invalid JSON, [`GeminiNluProvider`](backend/app/agents/provider.py) transparently falls back to `DeterministicNluProvider` without interrupting the conversation.
  - **No Direct AI Writes:** LLM JSON never executes TMS API calls directly; `ConversationOrchestrator` validates IST dates, Sundays, 6-digit pincodes, `BrandConfig.allowed_actions`, and explicit customer confirmation before enqueueing `TmsWriteOutbox`.
- **Limitations:** `GEMINI_API_KEY` is not provisioned in this workspace, so live Google Gemini accuracy, latency, and token cost remain unmeasured (`300/300` evaluation ran under `DeterministicNluProvider`).

## 11. Known Limitations
- **Live Gemini API (`GEMINI_API_KEY`):** Not configured in this workspace; Gemini JSON formatting and PII redaction are verified with mocked provider tests, while live cloud Gemini accuracy/latency/cost remain unmeasured.
- **Single-Replica Gateway Rate Limiter:** `tms-gateway` uses in-memory `DashMap` + file snapshot (`RATE_LIMIT_STATE_PATH`) + `60s` startup quarantine; horizontal multi-replica Redis coordination is designed in [ADRs](docs/architecture/rust-architecture-decisions.md) but intentionally omitted here.
- **Production Auth Defaults:** In `development`, `OPS_API_KEY` and `TMS_WEBHOOK_SECRET` default to empty strings for local DX; deploying with `APP_ENV=production` enforces non-empty secrets (`validate_production_safety`).
