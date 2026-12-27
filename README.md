# Dellivery NDR Rescue Agent

Production-minded hybrid Python + Rust AI-powered Non-Delivery Report (NDR) Rescue Agent and Operations Command Center built for Dellivery's last-mile D2C logistics operations.

> **Verification Transparency Note:** This repository is a verified engineering prototype. Core Rust (`15/15`), Python (`40/41`, `1` live sandbox test skipped offline), cross-process Python-to-Rust TCP integration, Next.js production build, and `300/300` fallback-NLU simulated-TMS evaluation passed locally. Live Docker daemon container startup, live cloud Gemini benchmarking, and a live 4-week merchant pilot were **not** run in this environment (see Section 15).

### Documentation Index
- [Architecture Overview](docs/architecture.md) · [Hybrid Rust Gateway Architecture](docs/architecture/rust-hybrid-architecture.md)
- [Rust Gateway Internal Contracts](docs/architecture/rust-gateway-api-contracts.md) · [Migration Plan](docs/architecture/rust-migration-plan.md) · [ADRs](docs/architecture/rust-architecture-decisions.md)
- [Discovery Report](docs/discovery.md) · [API Contracts](docs/api-contracts.md) · [Operations Console Guide](docs/ops-console.md)
- [Final Audit Report](docs/final-audit-report.md) · [300-Case Evaluation Report](docs/evaluation-report.md) · [5-Minute Demo Script](docs/demo-script.md) · [FDE Technical Walkthrough](docs/fde-walkthrough.md)

---

## 1. Project Overview
Dellivery NDR Rescue automates multilingual customer outreach on chat after a failed Cash-on-Delivery (COD) attempt, validates delivery fixes against strict deterministic policies, executes idempotent TMS write-backs through an isolated Rust outbound gateway (`tms-gateway`), and equips operations staff with a unified Next.js command center and real-time human takeover.

## 2. Problem Statement
- **~18%** of COD shipments fail on the first delivery attempt, creating an NDR event.
- Dellivery's 40-person NDR desk manually calls from spreadsheets, reaching only **~35%** of customers before Return-to-Origin (RTO) triggers.
- Baseline pilot RTO stands at **31%**, costing brands **INR 150–200** in two-way freight per RTO.
- **Pilot Targets (Design Goals, Not Measured Live Pilot Results):** Cut RTO from **31% to < 24%**, achieve **> 70%** re-attempt success, reach customers within **30 minutes**, keep median resolution **< 2 hours**, and keep AI + messaging cost **< INR 10 per rescued shipment**.

## 3. System Architecture

```mermaid
flowchart LR
    UI["Next.js 15 Ops Console & Web Chat<br/>(Port 3000)"]
    PyAPI["Python FastAPI Backend (Port 8000)<br/>- /api/ops/*, /api/eval/*, /healthz, /readyz<br/>- ConversationOrchestrator (12 states) & Policy<br/>- Gemini / Deterministic Fallback NLU<br/>- OutboxService, NdrPoller, ReminderWorker"]
    DB[("PostgreSQL 16 / SQLite<br/>(Owned Exclusively by Python)<br/>8 Core Tables + Outbox")]
    RustGW["Rust TMS Gateway (Axum, Internal Port 8080)<br/>- Dual-Secret Auth & Bounded Deadlines<br/>- Per-Tenant Rate Limiter (25 rpm) + Startup Quarantine<br/>- Zero 5xx Write Retries; Pre-Send vs Ambiguous Errors<br/>- Hashed-AWB Tracing & Prometheus /metrics"]
    TMS["Dellivery TMS API<br/>(30 req/min/key, 429, random 5xx)"]

    UI <-->|"HTTP / JSON"| PyAPI
    PyAPI <-->|"SQLAlchemy 2.x"| DB
    PyAPI <-->|"TMS_GATEWAY_MODE=rust<br/>Internal HTTP + X-Gateway-Token<br/>+ X-TMS-API-Key + Idempotency-Key"| RustGW
    PyAPI -.->|"TMS_GATEWAY_MODE=python<br/>(Fallback Direct HTTPX)"| TMS
    RustGW <-->|"HTTPS Bearer + Idempotency-Key"| TMS
```

## 4. Python vs. Rust Responsibilities

| Component | Owned Responsibilities |
|---|---|
| **Python FastAPI (`backend/`)** | Primary application backend; 12-state `ConversationOrchestrator`, Gemini structured JSON + deterministic fallback NLU, IST calendar & address/pincode policy checks, SQLAlchemy/Alembic schema (8 tables), `tms_write_outbox` + UUIDv5 `Idempotency-Key` generation, per-AWB locking, ambiguous write `GET` reconciliation (`OutboxService`), one-time reminder worker, human takeover/release, `/api/ops/*`, and `/api/eval/*`. Switches outbound transport via `TMS_GATEWAY_MODE=python\|rust`. |
| **Rust TMS Gateway (`tms-gateway/`)** | Dedicated outbound TMS HTTP gateway (`Axum`/`Tokio`/`Reqwest`); constant-time dual-secret internal auth (`X-Gateway-Token`), per-tenant priority rate limiting (`25 rpm`, `HIGH`/`LOW`), `60s` startup quarantine / snapshot persistence, unshortened `429 Retry-After` cooldowns, bounded request deadlines, drain-safe `SIGTERM` shutdown (`12s`), zero blind `5xx` write retries, `UPSTREAM_AUTH` (`401`/`403`) separation, salted AWB-hashed JSON tracing, and low-cardinality Prometheus `/metrics`. |
| **Next.js (`frontend/`)** | Operations Command Center UI (`/`, `/shipments`, `/shipments/[awb]`, `/conversations`, `/conversations/[id]`, `/brands`) and mobile-friendly customer web chat (`/chat`). |

## 5. Technology Stack
- **Backend:** Python 3.11, FastAPI, SQLAlchemy 2.x (async), Alembic, HTTPX, Pydantic v2, Uvicorn.
- **TMS Gateway:** Rust (`rust-version = "1.88"`), Axum 0.7, Tokio, Reqwest (`rustls-tls`), Serde, DashMap, Subtle, Secrecy, Tracing, Wiremock.
- **Database:** PostgreSQL 16 (production / Docker Compose) and `aiosqlite` (local tests).
- **AI / NLU:** `google-genai` (Gemini structured JSON) behind `BaseNluProvider` + deterministic safety/policy engine and `DeterministicNluProvider` fallback.
- **Frontend:** Next.js 15, React 19, TypeScript, Tailwind CSS, TanStack React Query.
- **Infrastructure:** Docker Compose (internal bridge network, persistent volumes, bounded grace shutdown).

## 6. Main Features
- **Five Multilingual NDR Flows:** `CUSTOMER_NOT_REACHABLE`, `ADDRESS_ISSUE`, `FUTURE_DELIVERY_REQUESTED`, `CUSTOMER_REFUSED`, and `COD_NOT_READY` across **English, Hindi, Hinglish, and Tamil** (including Roman Tamil).
- **Safety & Compliance Guardrails:** Instant `STOP` opt-out suppression, non-argumentative abusive-customer closure (`0` TMS writes), strict no-discount/no-refund promises, PII/secret scrubbing in logs and Gemini prompts, and human takeover AI suppression.
- **Resilient Write-Back & Recovery:** Pre-send failures (`ConnectError`, `GATEWAY_DRAINING`, `STARTUP_QUARANTINE`, `429 RATE_LIMITED`) reset outbox rows cleanly without false success; post-send failures (`5xx`, write timeout) trigger `AMBIGUOUS_WRITE` -> `GET /v1/shipments/{awb}` reconciliation.
- **Operations Console & Metrics:** Real DB-backed KPIs (distinguishing measured metrics from `₹175` estimated RTO savings), 11-column filterable queue, chronological timelines, brand policies, human takeover/release, and `/chat`.

## 7. Setup Instructions (Local)

```powershell
# 1. Rust TMS Gateway (from repo root)
cd tms-gateway
cargo build --release

# 2. Python Backend
cd ..\backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\alembic.exe upgrade head

# 3. Frontend
cd ..\frontend
npm install
npm run build
```

## 8. Environment Configuration

Copy `.env.example` to `.env` before running:
```powershell
Copy-Item .env.example .env
```

Key environment variables:
- `APP_ENV` (`development` | `production`)
- `DATABASE_URL` (PostgreSQL asyncpg URL, or SQLite async for local testing)
- `TMS_BASE_URL` (`https://d2fx6o52qv8n2b.cloudfront.net`) & `TMS_API_KEY`
- `TMS_GATEWAY_MODE` (`python` default | `rust` for hybrid gateway routing)
- `TMS_GATEWAY_URL` (`http://localhost:8080` locally, `http://tms-gateway:8080` in Docker Compose)
- `GATEWAY_SHARED_SECRET` (required in production when `TMS_GATEWAY_MODE=rust`; `GATEWAY_SHARED_SECRET_NEXT` optional for zero-downtime key rotation)
- `STARTUP_QUARANTINE_SECONDS` (`60` default in Rust memory mode; `RATE_LIMIT_STATE_PATH` optional for snapshot persistence)
- `WRITE_RETRY_ON_429` (`false` mandatory default)
- `LLM_PROVIDER` (`gemini` | `fallback`), `GEMINI_API_KEY`, `OPS_API_KEY`, `PII_HASH_SALT`, `EVAL_ENDPOINTS_ENABLED`

## 9. Docker Compose Instructions

**Hybrid Mode (`db` + `tms-gateway` + `backend` + `frontend`):**
```powershell
# Set TMS_GATEWAY_MODE=rust and GATEWAY_SHARED_SECRET in .env
docker compose up --build
```
- `tms-gateway` listens strictly on internal port `8080` (`expose: ["8080"]`, no public host port) on `dellivery_internal` network, persists snapshots to `tms_gateway_state`, and shuts down gracefully (`SHUTDOWN_GRACE_SECONDS=12`, `stop_grace_period=15s`).
- **Python-Only Fallback Mode (without Rust):** With `TMS_GATEWAY_MODE=python`, `backend` requires only `db`:
  ```powershell
  docker compose up db backend frontend --build
  ```

## 10. API Endpoints

- **Mandatory Evaluation Contracts (`EVAL_ENDPOINTS_ENABLED=true`, `404` in production):**
  - `POST /api/eval/conversations` — `{"awb", "tms_api_key"}` -> `{"conversation_id", "messages": [{"text"}]}`
  - `POST /api/eval/conversations/{id}/messages` — `{"text"}` -> `{"messages": [{"text"}]}`
- **Python Health & Ops (`/api/ops/*` protected when `OPS_API_KEY` is set):**
  - `GET /healthz`, `GET /readyz` (depends on DB + local gateway readiness, **never** fails `503` on temporary upstream TMS outages)
  - `GET /api/ops/metrics`, `/shipments`, `/shipments/{awb}`, `/shipments/{awb}/timeline`, `/conversations`, `/conversations/{id}`, `POST .../takeover`, `POST .../release`, `POST .../messages`, `GET/PUT /brands`, `POST /chat/start`, `POST /chat/{id}/messages`
- **Rust Gateway Internal API (`tms-gateway:8080`):**
  - `GET /healthz`, `GET /readyz`, `GET /metrics`, `GET /internal/v1/upstream-status`
  - `GET /internal/v1/ndr`, `GET /internal/v1/shipments/{awb}`, `GET /internal/v1/pincodes/{pincode}`
  - `POST /internal/v1/shipments/{awb}/{reattempt,address,payment-mode,rto,opt-out}` (all require `X-Gateway-Token`, `X-TMS-API-Key`, and unmodified `Idempotency-Key`)

## 11. Test & Build Commands

```powershell
# Rust TMS Gateway (fmt, clippy, unit+wiremock suite, release binary)
cd tms-gateway
cargo fmt --check
cargo clippy --all-targets --offline -- -D warnings
cargo test --offline
cargo build --release --offline

# Python Backend (all unit, Phase B, outbox, ops, eval & cross-process Rust tests)
cd ..\backend
.\.venv\Scripts\python.exe -m pytest -v

# Live TMS Sandbox Integration (requires network & sandbox reachability)
$env:RUN_SANDBOX_TESTS="1"; .\.venv\Scripts\python.exe -m pytest -m integration -v

# Frontend Production Build
cd ..\frontend
npm run build
```

## 12. 300-Case Evaluation Instructions

```powershell
cd backend
$env:LLM_PROVIDER="fallback"
.\.venv\Scripts\python.exe -m app.evaluation.runner --dataset <path-to-sample_conversations.jsonl> --report eval_report.json
```

## 13. Complete End-to-End Demo Walkthrough

See [docs/demo-script.md](docs/demo-script.md) for the timed 5-minute walkthrough covering:
1. Incoming NDR event (`POST /v1/sandbox/ndr` or `NdrPoller` ingestion)
2. Automated multilingual outreach (`/chat` or `POST /api/eval/conversations`)
3. Customer response & policy validation (IST non-Sunday slot / pincode validation)
4. Confirmation & idempotent TMS write-back through Rust Gateway (`outbox` `Idempotency-Key` -> `REATTEMPT_SCHEDULED`)
5. Real-time Operations Dashboard KPI & Shipment Queue update
6. Chronological Shipment Timeline & Outbox inspection
7. Operator Human Takeover (`POST /api/ops/conversations/{id}/takeover` -> AI silence -> manual reply -> `release`)

## 14. Performance & Reliability Benchmark (Local Loopback Mock TMS)

Measured on equivalent `20 GET /shipments + 5 POST /reattempt` local loopback workloads (`STARTUP_QUARANTINE_SECONDS=0`, `30 rpm` bucket):
- **Python mode (`TmsClient`):** `total = 157.54 ms`, `mean = 6.30 ms`, `p50 = 6.16 ms`, `p95 = 7.10 ms`; sent **`5` HTTP attempts** on an injected `500` write (legacy blind retry loop).
- **Rust mode (`RustGatewayTmsClient` -> `tms-gateway.exe`):** `total = 407.93 ms`, `mean = 16.32 ms`, `p50 = 15.69 ms`, `p95 = 31.39 ms` (`+10.02 ms` mean loopback proxy hop overhead), **`8.21 MB`** Rust working-set RSS, and sent **`1` HTTP attempt** (`0` blind retries) on an injected `500` write before delegating to Python `OutboxService` `GET` reconciliation.

## 15. Known Limitations & Live vs. Simulated Verification Status

- **Verified & Passed Locally:**
  - **15/15** Rust `tms-gateway` tests (`wiremock` upstream mocks), `cargo fmt --check`, `cargo clippy --all-targets -- -D warnings`, and `cargo build --release --offline`.
  - **40/41** Python backend tests (`1` live sandbox test skipped offline), including **8** Phase B & cross-process Python -> live `tms-gateway.exe` -> local HTTP mock TMS tests.
  - **8/8** Next.js routes compiled cleanly (`npm run build`).
  - **300/300** gold conversation evaluation previously verified in `LLM_PROVIDER=fallback` mode with `InMemorySandboxTmsTransport` (`1/1` live TMS sandbox test verified in earlier Phase 4 run).
- **Not Executed / Blocked by Host Environment:**
  - **Docker Engine / PostgreSQL Containers:** Docker Engine daemon is not running on this host (`//./pipe/docker_engine` unavailable), so `docker build`, `docker compose up`, and live PostgreSQL container tests (`SELECT ... FOR UPDATE`) were not executed here.
  - **Live Gemini API Benchmark:** `GEMINI_API_KEY` is not present locally; Gemini JSON parsing/PII scrubbing ran mocked, not live.
  - **Live Sandbox Through Rust:** `RUN_SANDBOX_TESTS=1` was skipped offline; Python -> Rust -> live `d2fx6o52qv8n2b.cloudfront.net` traffic awaits live deployment with valid `.env` credentials.
  - **Horizontal Rate-Limit Scaling:** Single-replica `tms-gateway` uses in-memory `DashMap` + optional file snapshot persistence; multi-replica Redis coordination (`Phase E`) is designed in ADRs but not yet implemented.
