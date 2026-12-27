# Hybrid Python + Rust Microservice Architecture

**Project:** Dellivery NDR Rescue Agent  
**Status:** Proposed Architecture — Revision 2 (Phase 1 Design — No Application Code Modified)  
**Scope:** Evolve outbound TMS communication into a dedicated Rust (`axum`/`tokio`/`reqwest`) gateway while keeping Python FastAPI, PostgreSQL/SQLite, AI orchestration, evaluation contracts, and Next.js unchanged.

---

## 1. Architectural Overview

The hybrid architecture isolates high-reliability upstream TMS I/O (per-tenant rate limiting, startup warm-up pacing, `HIGH`/`LOW` priority queueing, `429 Retry-After` coordination, bounded deadlines, response normalization, and PII/AWB-safe tracing) into a single Rust microservice (`tms-gateway`), while Python FastAPI remains the sole owner of business logic, conversation state, AI orchestration, PostgreSQL persistence, and write-back idempotency.

```mermaid
flowchart LR
    UI["Next.js Operations Console<br/>& Customer Web Chat<br/>(Unchanged)"]
    PyAPI["Python FastAPI Backend<br/>- /api/ops/*, /api/eval/*, /healthz, /readyz<br/>- ConversationOrchestrator & Policy Engine<br/>- Gemini / Deterministic Fallback NLU<br/>- OutboxService, NdrPoller, ReminderWorker"]
    DB[("PostgreSQL 16 / SQLite<br/>(Owned Exclusively by Python)<br/>8 Core Tables + Outbox")]
    RustGW["Rust TMS Gateway (Axum + Tokio)<br/>- Dual-Secret Internal Auth & Correlation IDs<br/>- Per-Tenant Limiter (25 rpm) + Startup Warm-Up<br/>- Read-Only 5xx Retries; Never Blind-Retry Writes<br/>- Bounded Deadlines & Drain-Safe Shutdown<br/>- Hashed-AWB Tracing & Low-Cardinality Metrics"]
    TMS["Dellivery TMS API<br/>https://d2fx6o52qv8n2b.cloudfront.net<br/>(30 rpm/key, 429, random 5xx)"]

    UI <-->|"HTTP / JSON"| PyAPI
    PyAPI <-->|"SQLAlchemy 2.x"| DB
    PyAPI <-->|"Internal HTTP + X-Gateway-Token<br/>+ X-TMS-API-Key + Idempotency-Key<br/>+ X-Request-Deadline-Ms"| RustGW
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
| Write `5xx` & Ambiguous Write Reconciliation | **Sole Owner** (`OutboxService._reconcile_ambiguous_write` via `GET /shipments/{awb}`) | **Never retries writes after `5xx`**; surfaces `AMBIGUOUS_WRITE` | Displays outbox status |
| Pre-Send vs. Post-Acceptance Failure Handling | Distinguishes `ConnectError` (pre-send) from post-accept timeouts | Distinguishes pre-send (`UPSTREAM_CONNECT_FAILED` / `GATEWAY_DRAINING` / `RATE_LIMITED`) from `AMBIGUOUS_WRITE` | None |
| Outbound TMS HTTP Pool, TLS, Timeouts | Adapter (`RustGatewayTmsClient`) | **Owner** (`reqwest` + connection pool + bounded deadlines) | None |
| Per-Tenant Rate Limiting (`25 rpm`), Startup Warm-Up, Priority | Passes `X-Request-Priority` + `X-Request-Deadline-Ms` | **Owner** (bucket per `sha256(tms_api_key)` + startup warm-up) | None |
| `429 Retry-After` Cooldown & Read-Only `5xx` Backoff | Receives normalized result/error | **Owner** (reads retry `429`/`5xx`; writes retry `429` pre-mutation only) | None |
| TMS Response Normalization & Structured Errors | Maps gateway errors cleanly (`TmsError` hierarchy) | **Owner** (`serde` typed models + canonical errors + `UPSTREAM_AUTH`) | None |

---

## 4. Behavioral Delta: Existing Python `TmsClient` vs. Proposed Rust Gateway

Code inspection of [`TmsClient._request`](../../backend/app/integrations/tms_client.py#L194-L320) shows an important asymmetry in the existing Python implementation:

| Upstream Condition | Existing Python `TmsClient._request` | Proposed Rust `tms-gateway` Behavior | Rationale |
|---|---|---|---|
| **HTTP `5xx` on Write (`is_write=True`)** | Retries inside `_request` up to `tms_max_retries=5` with exponential backoff (`0.5 * 2^(attempt-1) + jitter`) before raising `TmsAmbiguousWriteError` | **0 retries (`AMBIGUOUS_WRITE` immediately on first `5xx`)** | HTTP `5xx` from TMS or CloudFront can occur *after* upstream persisted the write. Blindly retrying inside a stateless proxy masks partial execution and wastes rate budget. Python's `OutboxService` must first reconcile truth via `GET /v1/shipments/{awb}` and issue at most one same-key retry only if state is still `NDR`. |
| **HTTP `429 + Retry-After` on Write** | Retries up to `tms_max_retries=5` after updating in-process `PriorityRateLimiter._paused_until` | **Retries at most `1` time** using the **exact supplied `Idempotency-Key`**, **only** when `Retry-After <= 5s` and `>= 10s` remains in the write deadline (`WRITE_RETRY_ON_429=true`) | **Documented Contract Assumption:** Upstream TMS enforces `30 req/min` at ingress/rate-limit middleware *before* any database or courier state mutation occurs. If a deployment ever violates this guarantee, set `WRITE_RETRY_ON_429=false` so writes fail immediately to Python `TmsRateLimitError`. |
| **Timeout / Drop After Sending Write** | Raises `TmsAmbiguousWriteError` immediately on attempt 1 | Returns `504 AMBIGUOUS_WRITE` immediately (`0` retries) | Post-transmission timeout means upstream mutation outcome is unknown. |
| **HTTP `5xx` / Timeout on Read (`GET`)** | Retries up to `tms_max_retries=5` with exponential backoff | Bounded retries (max `2` retries = `3` attempts) bounded by `GATEWAY_READ_DEADLINE_MS=25000` | Reads are idempotent; bounded retry caps latency well under Python's `30s` HTTP client timeout. |
| **Upstream `401` / `403`** | Raises `TmsValidationError` | Classifies as **`UPSTREAM_AUTH`** (`401`/`403`), **0 retries** | Separates broken/revoked tenant credentials from shipment data validation errors (`SUNDAY`, `BAD_PINCODE`) for alerting and secret rotation. |

---

## 5. Write-Back, Idempotency & Failure Reconciliation Flow

Python retains sole ownership of persistent idempotency and state reconciliation. **Hard invariant: neither Rust nor Python may ever report `SUCCEEDED` for a write without either an upstream `200 OK` confirmation or verified `GET /v1/shipments/{awb}` reconciliation matching the intended state.**

```mermaid
sequenceDiagram
    participant Py as Python OutboxService
    participant DB as PostgreSQL
    participant RS as Rust TMS Gateway
    participant TMS as Dellivery TMS API

    Py->>DB: Lock Shipment AWB + Persist Outbox(IN_FLIGHT, idem_key)
    Py->>RS: POST /internal/v1/shipments/{awb}/reattempt<br/>Headers: X-Gateway-Token, X-TMS-API-Key, Idempotency-Key

    alt Pre-Transmission Failure (Py ConnectError to Rust, OR Rust Rejects 401/429/503 Drain/Upstream ConnectError)
        RS-->>Py: Transport ConnectError OR 401 GATEWAY_AUTH / 429 RATE_LIMITED / 503 Pre-Send
        Note over Py: Request NEVER reached TMS handler;<br/>DO NOT mark SUCCEEDED.<br/>Keep IN_FLIGHT -> same-key retry or NEEDS_HUMAN_REVIEW
    else Rust Sends Upstream Write to TMS (15s Hard Write Deadline)
        RS->>TMS: POST /v1/shipments/{awb}/reattempt (same Idempotency-Key)
        alt 200 OK
            TMS-->>RS: Shipment JSON
            RS-->>Py: 200 OK (normalized TmsShipment)
            Py->>DB: Mark Outbox SUCCEEDED + Conversation RESOLVED
        else 401 / 403 Invalid TMS Key
            TMS-->>RS: 401/403
            RS-->>Py: 401/403 {category: "UPSTREAM_AUTH", retryable: false}
            Py->>DB: Flag NEEDS_HUMAN_REVIEW (credential failure; no retry)
        else 422 Validation Error (SUNDAY / BAD_PINCODE / BAD_DATE)
            TMS-->>RS: 422 {error: {code, message}}
            RS-->>Py: 422 {code, category: "VALIDATION", retryable: false}
            Py->>DB: Mark Outbox FAILED_VALIDATION -> re-prompt customer
        else 5xx / ReadTimeout / Drop After Acceptance OR Py ReadTimeout
            TMS-->>RS: 5xx or Post-Send Timeout/Drop
            RS-->>Py: 502/504 {code: "AMBIGUOUS_WRITE", category: "AMBIGUOUS_WRITE"}
            Note over Py: Maps to TmsAmbiguousWriteError
            Py->>RS: GET /internal/v1/shipments/{awb}
            RS->>TMS: GET /v1/shipments/{awb}
            TMS-->>RS: Current shipment + timeline
            RS-->>Py: 200 OK (TmsShipment)
            Py->>Py: Reconcile: SUCCEEDED if landed, at most 1 same-key retry if NDR, else NEEDS_HUMAN_REVIEW
        end
    end
```

---

## 6. Rate-Limit Coordination, Restart State Loss & `429` Cooldown

1. **Tenant-Scoped Buckets:** Because Dellivery TMS enforces `30 req/min` **per API key**, Rust keys sliding-window buckets by `sha256(tms_api_key)` (never storing or logging raw keys), targeting `25 req/min` with `3` slots reserved for `HIGH` priority requests (`HIGH` = live actions/pincode/write-back; `LOW` = `NdrPoller`). Idle tenant buckets older than `5 minutes` are evicted automatically so arbitrary evaluation keys cannot leak memory.
2. **In-Memory State Loss on Rust Restart & Startup Cooldown Protection:**
   - In single-replica `RATE_LIMIT_BACKEND=memory` mode, the 60-second sliding-window timestamps and any active `paused_until` timestamp from a recent upstream `429` are stored only in RAM. If `tms-gateway` restarts or crashes mid-minute, that window state is lost—meaning unthrottled post-restart traffic could overlap with pre-restart calls and exceed upstream's `30 req/min` limit.
   - **Startup Warm-Up Mechanism (Always Active in Memory Mode):** On boot (`t = 0`), `tms-gateway` activates a **Startup Warm-Up Window** (`STARTUP_WARMUP_SECONDS=60`):
     - During the initial **`STARTUP_LOW_HOLD_SECONDS=15`**, all `LOW`-priority requests (`NdrPoller`) wait before entering the upstream pool (preventing startup polling storms).
     - Across the full `60s` warm-up window, **per-tenant egress is paced conservatively** (`STARTUP_WARMUP_RPM=12`, maximum `4` tokens per `15s` sub-window) rather than releasing all `25` tokens in an initial burst. Once `uptime >= 60s`, the bucket opens to the standard `25 req/min` budget.
     - Note: When Redis mode (`RATE_LIMIT_BACKEND=redis`) is enabled for multi-replica deployments, both the sliding window and `paused_until` keys live in Redis and survive Rust container restarts without cold-start blind spots.
3. **`429 Retry-After` Cooldown Handling:**
   - Any upstream `429` clamps `Retry-After` to `[1s, 60s]` (default `2s` if unparseable) and updates `paused_until = max(paused_until, now + retry_after)` on that tenant's bucket.
   - Subsequent callers (`HIGH` and `LOW`) pause until `paused_until` **only if** waiting leaves enough remaining request deadline for an upstream attempt (`remaining_deadline >= paused_remaining + min_attempt_budget`). If waiting would blow the caller's bounded deadline, Rust **fails fast immediately** with `429 RATE_LIMITED` + `retry_after_seconds` so upstream queues and worker threads never pile up.
4. **Multi-Instance Scaling:**
   - **Single Rust Gateway replica + N Python replicas:** Recommended initial hybrid topology; all Python FastAPI workers share one centralized rate limiter with zero Redis infrastructure.
   - **Multiple Rust Gateway replicas:** Swap Rust's `RateLimiter` trait from `InMemorySlidingWindow` to `RedisLuaSlidingWindow` (`tms_rl:{tenant_hash}` + `tms_cd:{tenant_hash}`), keeping rate budget and `429` cooldown globally consistent without adding Kafka or RabbitMQ.

---

## 7. Health Separation, Bounded Deadlines & Graceful Shutdown

### A. Separating Process Readiness from Upstream TMS Dependency Health

Temporarily failing `tms-gateway` readiness during a transient TMS blip causes Docker/load balancers to drop traffic and turn recoverable upstream errors into blind Python `ConnectError`s. Health endpoints are strictly separated:

| Endpoint | Purpose | Checks Performed | When It Returns `503` |
|---|---|---|---|
| `GET /healthz` | **Process Liveness** | Axum/Tokio event loop responsive (no DB, no Redis, no TMS call) | Only when process is hung/unresponsive |
| `GET /readyz` | **Gateway Readiness** | Config/secrets loaded, HTTP pool ready, rate-limiter backend ready (`memory` or `redis` ping), and **not draining (`SIGTERM`)** | Only on startup initialization failure, Redis unavailability (if Redis mode active), or active shutdown drain |
| `GET /internal/v1/upstream-status` *(+ passive summary field in `/readyz`)* | **Upstream Dependency Telemetry** | Passive state from recent TMS call results (`last_upstream_status`, `last_success_at`, consecutive error count, active `429` cooldown count) — **never** fails `/readyz` and does not consume rate-limit quota per readiness poll | Always returns `200 OK` JSON telemetry (`X-Gateway-Token` protected) |

### B. Exact Nested Timeout & Retry Budgets

Every timeout strictly satisfies `upstream_attempt < gateway_request_deadline < python_client_timeout` so Rust always cancels cleanly and returns a deterministic structured error before Python drops the TCP socket:

| Layer | Read (`GET`) Budget | Write (`POST`) Budget | Behavior on Exhaustion |
|---|---|---|---|
| **Rust -> TMS Connect Timeout** | `2.0s` (`TMS_CONNECT_TIMEOUT_MS=2000`) | `2.0s` (`TMS_CONNECT_TIMEOUT_MS=2000`) | Pre-send failure (`UPSTREAM_CONNECT_FAILED`) |
| **Rust -> TMS Per-Attempt Request Timeout** | `8.0s` (`TMS_READ_TIMEOUT_MS=8000`) | `10.0s` (`TMS_WRITE_TIMEOUT_MS=10000`) | Read retries if budget left; Write returns `504 AMBIGUOUS_WRITE` |
| **Rust Bounded Total Request Deadline** | `25.0s` (`GATEWAY_READ_DEADLINE_MS=25000`) | `15.0s` (`GATEWAY_WRITE_DEADLINE_MS=15000`) | Read: `504 TRANSIENT_READ` / `429 RATE_LIMITED`; Write: `504 AMBIGUOUS_WRITE` / `429 RATE_LIMITED` |
| **Rust Retry Budget** | Max `2` retries (`3` attempts total) on `5xx`/`429`/read timeout | `0` retries on `5xx` or post-send timeout; max `1` retry on pre-mutation `429` (`Retry-After <= 5s`) | Bounded by remaining `min(gateway_deadline, X-Request-Deadline-Ms)` |
| **Python `RustGatewayTmsClient` Timeout** | Connect `1.5s`, Total `30.0s` | Connect `1.5s`, Total `20.0s` | `ConnectError` -> pre-send failure; `ReadTimeout` on write -> `TmsAmbiguousWriteError` |

### C. Graceful Shutdown Bounded Below Caller Budgets

- Upon `SIGTERM`/`SIGINT`:
  1. Immediately flip internal `draining = true` (`/readyz` transitions to `503 draining`) and stop accepting new TCP connections.
  2. Any requests **queued inside the rate limiter** (not yet sent upstream) abort immediately with `503 GATEWAY_DRAINING` (`pre_send: true`) so callers fail fast with zero mutation risk.
  3. Already-transmitted in-flight requests are given **`SHUTDOWN_GRACE_SECONDS = 12s`** (`docker-compose` `stop_grace_period: 15s`), capped individually by each request's remaining deadline (`min(remaining_request_deadline, SHUTDOWN_GRACE_SECONDS)`). Because `12s` is strictly smaller than Python's `20.0s` write timeout (and `<= 15.0s` write deadline / caller `X-Request-Deadline-Ms`), shutdown cannot exceed an active caller's timeout budget before returning a structured `AMBIGUOUS_WRITE` or `200 OK`.

---

## 8. Security, Secret Rotation, Hashed-AWB Logging & Safe Metrics

- **Dual-Secret Zero-Downtime Rotation (`GATEWAY_SHARED_SECRET`):**
  - Rust accepts both `GATEWAY_SHARED_SECRET` and optional `GATEWAY_SHARED_SECRET_NEXT` (checked via constant-time `subtle::ConstantTimeEq`).
  - Zero-downtime rotation sequence: (1) configure `GATEWAY_SHARED_SECRET_NEXT=<new>` on Rust and roll Rust; (2) roll Python `GATEWAY_SHARED_SECRET=<new>`; (3) promote `<new>` to primary on Rust and clear `GATEWAY_SHARED_SECRET_NEXT`.
- **Tenant Key Rotation (`TMS_API_KEY`):**
  - Python passes `X-TMS-API-Key` per request; rotating `TMS_API_KEY` in Python cleanly shifts new traffic to the new `sha256(key)` bucket while old in-memory buckets age out automatically after `5m` idle TTL. Rust stores keys in `secrecy::SecretString` and rejects invalid upstream keys distinctly as `UPSTREAM_AUTH`.
- **Hashed AWB Logging & Strict PII Redaction:**
  - Rust **never** logs plaintext AWBs, raw pincodes, customer names, phone numbers, addresses, `X-Gateway-Token`, `X-TMS-API-Key`, or HTTP request/response bodies.
  - Every request span logs only: `correlation_id`, `route_pattern` (e.g., `/internal/v1/shipments/:awb/reattempt`, never interpolated AWB/pincode), `awb_hash = sha256(LOG_HASH_SALT + ":" + awb)[:16]`, `method`, `status_code`, `error_category`, `priority`, `attempt`, and `latency_ms`. If `LOG_HASH_SALT` is unset in non-dev environments, Rust refuses startup (`fail closed`), matching Python `settings.validate_production_safety()`.
- **Safe Low-Cardinality Metrics (`GET /metrics`):**
  - Export Prometheus metrics strictly without PII, secrets, or unbounded high-cardinality IDs (**forbidden labels:** `awb`, `awb_hash`, `pincode`, `phone`, `idempotency_key`, raw API keys):
    - `tms_gateway_requests_total{route, method, status_class, error_category, priority}`
    - `tms_gateway_request_duration_seconds{route, priority}`
    - `tms_gateway_upstream_duration_seconds{route, upstream_status}`
    - `tms_gateway_rate_limit_wait_seconds{priority}`
    - `tms_gateway_rate_limited_429_total{route}`
    - `tms_gateway_ambiguous_writes_total{route}`
    - `tms_gateway_auth_errors_total{scope}` (`scope` in `{"gateway", "upstream"}`)
- **Network Isolation:** In Docker Compose, `tms-gateway` uses `expose: ["8080"]` on the private internal network with no host port published by default.

---

## 9. Deployment Topology

```yaml
# Target Docker Compose Service Topology (Preview)
services:
  db:            # postgres:16-alpine (port 5432, owned by backend)
  tms-gateway:   # Rust Axum binary (internal port 8080, stop_grace_period: 15s, healthcheck /readyz)
  backend:       # Python FastAPI (port 8000, depends_on: db + tms-gateway, TMS_GATEWAY_MODE=rust)
  frontend:      # Next.js (port 3000, depends_on: backend)
```

---

## 10. Benchmark Hypothesis Disclaimer

Expected benefits of extracting the Rust TMS Gateway—lower tail latency overhead on connection pooling, predictable memory footprint under concurrent polling + evaluation load, and centralized cross-worker rate-limit coordination across multiple Python FastAPI workers—are **architectural hypotheses** until benchmarked under parity load tests against the existing Python `HTTPX` implementation.
