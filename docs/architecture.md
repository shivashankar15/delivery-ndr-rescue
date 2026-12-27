# System Architecture — Dellivery NDR Rescue Agent

## Overview
Dellivery NDR Rescue uses an incremental **hybrid Python + Rust architecture** that keeps all domain logic, AI orchestration, and persistence in Python FastAPI while isolating outbound TMS HTTP communication, priority rate limiting, and upstream failure boundaries inside a stateless Rust (`Axum`) gateway (`tms-gateway`):

```
+-----------------------+       +----------------------------------------+       +--------------------------+
|  Next.js Ops Console  | <---> |  Python FastAPI Backend (backend/app/) | <---> | PostgreSQL 16 / SQLite   |
|  (TypeScript/React)   |       |  - /api/eval/* & /api/ops/* & /readyz  |       | (8 core tables + outbox) |
+-----------------------+       |  - ConversationOrchestrator & Policy   |       +--------------------------+
                                |  - Gemini NLU / Deterministic Fallback |
                                |  - OutboxService, NdrPoller, Reminders |
                                +----+------------------------------+----+
                                     |                              |
             TMS_GATEWAY_MODE=python |                              | TMS_GATEWAY_MODE=rust
             (Direct HTTPX Fallback) |                              v
                                     |           +-------------------------------------+
                                     |           | Rust TMS Gateway (tms-gateway/)     |
                                     |           | - Dual-secret X-Gateway-Token auth  |
                                     |           | - 25 rpm priority limiter + 60s     |
                                     |           |   startup quarantine / snapshots    |
                                     |           | - Zero 5xx write retries; unbounded |
                                     |           |   Retry-After; hashed-AWB logs      |
                                     |           +------------------+------------------+
                                     |                              |
                                     +------------->+---------------+
                                                    v
                                         +---------------------+
                                         | Dellivery TMS API   |
                                         | (30 rpm, 429, 5xx)  |
                                         +---------------------+
```

## Core Design Principles
1. **Idempotent Write Outbox & Reconciliation:** Python `OutboxService` persists every TMS mutation in `tms_write_outbox` with a deterministic UUIDv5 `Idempotency-Key` before execution. Rust passes `Idempotency-Key` verbatim, **never retries writes after `5xx`**, and distinguishes pre-send failures (`GATEWAY_DRAINING`, `STARTUP_QUARANTINE`, `RATE_LIMITED`, connect failures) from post-send `AMBIGUOUS_WRITE` so Python reconciles cleanly via `GET /v1/shipments/{awb}`.
2. **Priority Rate-Limit Coordination & Startup Safety:** `tms-gateway` targets `25 req/min` per tenant (`sha256(X-TMS-API-Key)`), reserving `3` slots for `HIGH`-priority customer actions over `LOW` background polling, honoring upstream `Retry-After` without shortening delays, keeping `WRITE_RETRY_ON_429=false` by default, and enforcing `60s` startup quarantine or persistent snapshot recovery across restarts.
3. **Open-NDR Drift Protection:** `POST /address`, `POST /payment-mode`, and `POST /opt-out` leave `GET /v1/ndr` `status="open"`. Local `conversations` and `opt_outs` tables ensure resolved/opted-out shipments are never re-messaged.
4. **Readiness Independence:** Neither Rust `/readyz` nor Python `/readyz` returns `503` solely due to a temporary upstream TMS outage.
5. **PII-Conscious Logging & Prompts:** Phone numbers, addresses, credentials, and raw AWBs (`awb_hash` in Rust, scrubbed JSON logs in Python) never appear in logs, Prometheus metrics, or Gemini prompts.

For detailed Rust contracts, migration phases, and decision records, see [docs/architecture/rust-hybrid-architecture.md](architecture/rust-hybrid-architecture.md), [rust-gateway-api-contracts.md](architecture/rust-gateway-api-contracts.md), [rust-migration-plan.md](architecture/rust-migration-plan.md), and [rust-architecture-decisions.md](architecture/rust-architecture-decisions.md).
