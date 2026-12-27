# Hybrid Python + Rust Microservice Architecture

**Project:** Dellivery NDR Rescue Agent  
**Status:** Proposed Architecture (Phase 1 Design — No Application Code Modified)  
**Scope:** Evolve outbound TMS communication into a dedicated Rust (`axum`/`tokio`/`reqwest`) gateway while keeping Python FastAPI, PostgreSQL/SQLite, AI orchestration, and Next.js unchanged.

---

## 1. Architectural Overview

The hybrid architecture isolates high-reliability upstream TMS I/O (per-tenant rate limiting, priority queueing, `429 Retry-After` coordination, `5xx` backoff, response normalization, and PII-safe tracing) into a single Rust microservice (`tms-gateway`), while Python FastAPI remains the sole owner of business logic, conversation state, AI orchestration, PostgreSQL persistence, and write-back idempotency.

```mermaid
flowchart LR
    UI["Next.js Operations Console<br/>& Customer Web Chat<br/>(Unchanged)"]
    PyAPI["Python FastAPI Backend<br/>- /api/ops/*, /api/eval/*, /healthz, /readyz<br/>- ConversationOrchestrator & Policy Engine<br/>- Gemini / Deterministic Fallback NLU<br/>- OutboxService, NdrPoller, ReminderWorker"]
    DB[("PostgreSQL 16 / SQLite<br/>(Owned Exclusively by Python)<br/>8 Core Tables + Outbox")]
    RustGW["Rust TMS Gateway (Axum + Tokio)<br/>- Internal Auth & Correlation IDs<br/>- Per-Tenant Priority Rate Limiter (25 rpm)<br/>- Retry / Backoff / Retry-After<br/>- Response Normalization & Error Mapping<br/>- PII-Safe Structured Tracing"]
    TMS["Dellivery TMS API<br/>https://d2fx6o52qv8n2b.cloudfront.net<br/>(30 rpm/key, 429, random 5xx)"]

    UI <-->|"HTTP / JSON"| PyAPI
    PyAPI <-->|"SQLAlchemy 2.x"| DB
    PyAPI <-->|"Internal HTTP + X-Gateway-Token<br/>+ X-TMS-API-Key + Idempotency-Key"| RustGW
    RustGW <-->|"HTTPS Bearer + Idempotency-Key"| TMS
```

---

## 2. Inventory of Existing TMS Calls & Callers

Inspection of `backend/app/` maps every existing outbound TMS call in [tms_client.py](../../backend/app/integrations/tms_client.py) to its callers:

| Upstream TMS Endpoint | Existing `TmsClient` Method | Existing Caller(s) | Priority | Mutating? |
|---|---|---|---|---|
| `GET /v1/ndr?status=open&page=..&per_page=50` | `get_ndr_page` | `NdrPoller.poll_once` (`workers/ndr_poller.py`) | `LOW` | No |
| `GET /v1/ndr?awb={awb}` | `get_ndr_by_awb` | `ConversationOrchestrator.start_eval_conversation` (`agents/orchestrator.py`) via `eval.py` & `ops.py` | `HIGH` | No |
| `GET /v1/shipments/{awb}` | `get_shipment` | `OutboxService.execute_write` pre-write check, `_reconcile_ambiguous_write`, `reconcile_pending_outbox` (`services/outbox_service.py`) | `HIGH` | No |
| `GET /v1/pincodes/{pincode}` | `check_pincode` | `ConversationOrchestrator._handle_address_flow` (`agents/orchestrator.py`) | `HIGH` | No |
| `POST /v1/shipments/{awb}/reattempt` | `schedule_reattempt` | `OutboxService._send_to_tms` (`services/outbox_service.py`) | `HIGH` | Yes (`Idempotency-Key`) |
| `POST /v1/shipments/{awb}/address` | `update_address` | `OutboxService._send_to_tms` | `HIGH` | Yes (`Idempotency-Key`) |
| `POST /v1/shipments/{awb}/payment-mode` | `switch_to_prepaid` | `OutboxService._send_to_tms` | `HIGH` | Yes (`Idempotency-Key`) |
| `POST /v1/shipments/{awb}/rto` | `confirm_rto` | `OutboxService._send_to_tms` | `HIGH` | Yes (`Idempotency-Key`) |
| `POST /v1/shipments/{awb}/opt-out` | `opt_out` | `OutboxService._send_to_tms` | `HIGH` | Yes (`Idempotency-Key`) |
| `POST /v1/sandbox/tenants` | `create_sandbox_tenant` | `scripts/create_sandbox_tenant.py` & `tests/test_sandbox_integration.py` (CLI/test helper; not runtime) | — | Test only |

---

## 3. Component Responsibility Matrix

| Responsibility | Python FastAPI (Retained) | Rust TMS Gateway (New) | Next.js (Unchanged) |
|---|---|---|---|
| Operations UI, Dashboard, Queue, Timeline, Web Chat | REST endpoints (`/api/ops/*`) | None | Full UI & React Query client |
| Mandatory Eval Endpoints (`/api/eval/*`) | Exact routes & schema preserved | Proxied TMS lookups/writes only | None |
| Conversation State Machine (12 states) & Policy Engine | **Owner** (`orchestrator.py`, `policy.py`) | None | Displays state |
| Multilingual NLU & Gemini Integration | **Owner** (`provider.py`, `language.py`) | None | Displays detected language |
| Persistent Database Schema & Migrations (Alembic) | **Sole Owner** (8 tables, `SELECT ... FOR UPDATE`) | **Stateless / No DB** (no SQLx; avoids dual truth) | None |
| Business Operation Identity & `Idempotency-Key` Generation | **Sole Owner** (`OutboxService` UUIDv5 + `tms_write_outbox`) | **Pass-through only** (never alters or regenerates key) | None |
| Ambiguous Write Reconciliation (`GET /shipments/{awb}`) | **Owner** (`_reconcile_ambiguous_write`, `reconcile_pending_outbox`) | Executes `GET /shipments/{awb}` & surfaces `AMBIGUOUS_WRITE` | Displays outbox status |
| Outbound TMS HTTP Pool, TLS, Timeouts | Adapter (`RustGatewayTmsClient`) | **Owner** (`reqwest` + connection pool) | None |
| Per-Tenant Rate Limiting (`25 rpm`) & `HIGH`/`LOW` Priority | Passes `X-Request-Priority` header | **Owner** (shared limiter per `sha256(tms_api_key)`) | None |
| `429 Retry-After` & Read `5xx` Exponential Backoff | Receives normalized result/error | **Owner** | None |
| TMS Response Normalization & Structured Errors | Maps gateway errors to existing `TmsError` subclasses | **Owner** (`serde` typed models + canonical errors) | None |

---

## 4. Write-Back, Idempotency & Failure Reconciliation Flow

Python retains full ownership of persistent idempotency and state reconciliation. Rust never generates a new `Idempotency-Key` and never silently converts an uncertain write into success.

```mermaid
sequenceDiagram
    participant Py as Python OutboxService
    participant DB as PostgreSQL
    participant RS as Rust TMS Gateway
    participant TMS as Dellivery TMS API

    Py->>DB: Lock Shipment AWB + Persist Outbox(IN_FLIGHT, idem_key)
    Py->>RS: POST /internal/v1/shipments/{awb}/reattempt<br/>Headers: X-Gateway-Token, X-TMS-API-Key, Idempotency-Key
    RS->>RS: Acquire HIGH-priority rate-limit token for tenant
    RS->>TMS: POST /v1/shipments/{awb}/reattempt (same Idempotency-Key)

    alt 200 OK
        TMS-->>RS: Shipment JSON
        RS-->>Py: 200 OK (normalized TmsShipment)
        Py->>DB: Mark Outbox SUCCEEDED + Conversation RESOLVED
    else 422 Validation Error (SUNDAY / BAD_PINCODE / BAD_DATE)
        TMS-->>RS: 422 {error: {code, message}}
        RS-->>Py: 422 {code, category: "VALIDATION", retryable: false}
        Py->>DB: Mark Outbox FAILED_VALIDATION -> re-prompt customer
    else Write Timeout / Transport Drop / 5xx Exhausted
        TMS-->>RS: Timeout or 5xx
        RS-->>Py: 504/502 {code: "AMBIGUOUS_WRITE", category: "AMBIGUOUS_WRITE"}
        Note over Py: Maps to TmsAmbiguousWriteError
        Py->>RS: GET /internal/v1/shipments/{awb}
        RS->>TMS: GET /v1/shipments/{awb}
        TMS-->>RS: Current shipment + timeline
        RS-->>Py: 200 OK (TmsShipment)
        Py->>Py: Reconcile state: SUCCEEDED if landed, 1 same-key retry if NDR, else NEEDS_HUMAN_REVIEW
    end
```

---

## 5. Rate-Limit Coordination & Multi-Instance Behavior

1. **Tenant-Scoped Buckets:** Because Dellivery TMS enforces `30 req/min` **per API key**, Rust keys rate-limit buckets by `sha256(tms_api_key)` (never storing or logging raw keys). Default target remains `25 req/min` with `3` slots reserved for `HIGH` priority requests (`HIGH` = live eval/chat/pincode/write-back; `LOW` = `NdrPoller`).
2. **`429 Retry-After` Propagation:** Any upstream `429` immediately updates the tenant bucket's `paused_until = now + Retry-After`, halting both `LOW` polling and competing `HIGH` callers for that tenant.
3. **Single-Instance vs. Multi-Instance Scaling:**
   - **Single Rust Gateway replica + N Python replicas (Recommended initial hybrid topology):** Multiple Python FastAPI workers can scale independently while sharing one Rust Gateway instance whose in-memory sliding-window limiter acts as the global coordinator—zero Redis required.
   - **Multiple Rust Gateway replicas (Horizontal Gateway scaling):** If >1 Rust Gateway replica is deployed, swap the Rust `RateLimiter` trait implementation from `InMemorySlidingWindow` to `RedisLuaSlidingWindow` (atomic Lua script keyed by `tms_rl:{tenant_hash}`), avoiding split rate budgets without adding Kafka or RabbitMQ.

---

## 6. Security & PII Considerations

- **Internal Authentication:** Every `/internal/v1/*` request requires `X-Gateway-Token` verified via constant-time comparison (`subtle::ConstantTimeEq`) against `GATEWAY_SHARED_SECRET`. `/healthz` and `/readyz` remain unauthenticated for container orchestrators.
- **Multi-Tenant Key Forwarding:** Python forwards the tenant TMS key per request via `X-TMS-API-Key` (supporting both configured `TMS_API_KEY` and dynamic keys passed to `POST /api/eval/conversations`). Rust holds it only in request memory (`secrecy::SecretString` / zeroized wrapper) and never logs or persists it.
- **PII Redaction in `tracing`:** Rust logs only `request_id`, `awb`, `method`, `path`, `status_code`, `latency_ms`, and `retry_attempt`. Response bodies (which contain `customer.phone` and `address.line1`) and request bodies for `/address` are never emitted to `tracing` spans or error logs.
- **Network Isolation:** In Docker Compose, `tms-gateway` binds only on the internal Docker bridge (`expose: ["8080"]`) with no public host port required in production.

---

## 7. Deployment Topology & Graceful Shutdown

```yaml
# Target Docker Compose Service Topology (Preview)
services:
  db:            # postgres:16-alpine (port 5432, owned by backend)
  tms-gateway:   # Rust Axum binary (internal port 8080, healthcheck /healthz)
  backend:       # Python FastAPI (port 8000, depends_on: db + tms-gateway, TMS_GATEWAY_MODE=rust)
  frontend:      # Next.js (port 3000, depends_on: backend)
```

- **Graceful Shutdown (`SIGTERM`/`SIGINT`):** Rust listens for shutdown signals via Tokio signal handlers, stops accepting new connections, and allows in-flight upstream TMS calls (up to `SHUTDOWN_GRACE_SECONDS=20`) to finish so Python receives deterministic responses rather than abrupt connection resets.
- **Timeouts & Cancellation:** Rust's per-attempt upstream timeout (e.g. `12s`) + retry deadline is strictly bounded below Python's gateway HTTP client timeout (e.g. `45s` for reads, `20s` for writes) so Rust cancels cleanly and returns structured `AMBIGUOUS_WRITE` instead of letting Python's socket drop blindly.

---

## 8. Benchmark Hypothesis Disclaimer

Expected benefits of extracting the Rust TMS Gateway—lower tail latency overhead on connection pooling, predictable memory footprint under concurrent polling + evaluation load, and centralized cross-worker rate-limit coordination across multiple Python FastAPI workers—are **architectural hypotheses** until benchmarked under parity load tests against the existing Python `HTTPX` implementation.
