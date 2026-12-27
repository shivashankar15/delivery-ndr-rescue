# Rust Hybrid Architecture Decision Records (ADRs)

---

## ADR-001: Keep Python FastAPI as Primary Domain/AI/DB Backend; Extract Only TMS Gateway to Rust
- **Context:** Python FastAPI already implements the 12-state conversation machine, Gemini structured-JSON integration, deterministic policy engine, SQLAlchemy/Alembic persistence, outbox reconciliation, ops APIs, and 300-case evaluation harness (32 unit tests + 1 live sandbox test passing).
- **Decision:** Keep all business logic, AI orchestration, database ownership, and HTTP APIs (`/api/ops/*`, `/api/eval/*`) in Python FastAPI; extract only outbound TMS HTTP communication, rate-limit coordination, retry/backoff, and response normalization into a Rust microservice.
- **Alternatives Considered:**
  - *Full Rust rewrite:* High risk, breaks 5-day velocity, loses mature `google-genai` / `SQLAlchemy` / `Alembic` ecosystem for zero business gain.
  - *Pure Python forever:* Works for single-process deployments, but multi-worker FastAPI splits `PriorityRateLimiter` across OS processes unless coordinated externally.
- **Consequences:** Zero disruption to existing domain logic or Next.js frontend; small internal HTTP hop (`<1ms` on local Docker network, to be benchmarked).

---

## ADR-002: Axum + Tokio + Reqwest + Serde + Tracing (and No SQLx)
- **Context:** Evaluating whether Rust `tms-gateway` should connect directly to PostgreSQL via `sqlx`.
- **Decision:** Build `tms-gateway` using **Axum, Tokio, Reqwest, Serde, and Tracing** as a **stateless** gateway without `sqlx` or direct DB access.
- **Rationale:**
  - Python + SQLAlchemy + Alembic already own the 8-table schema and `tms_write_outbox`. Giving Rust direct DB access via `sqlx` would create two sources of truth, duplicate schema definitions, and split migration governance.
  - Outbound rate-limit windows (`60s` sliding window) are ephemeral operational state; keeping them in memory (or Redis if multi-replica) avoids polluting PostgreSQL with 25-rpm write churn.
- **Reversibility:** If future requirements demand persistent audit logs or webhook buffering inside Rust, `sqlx` can be added strictly to Rust-owned tables later.

---

## ADR-003: Synchronous Internal HTTP Gateway Without Kafka or RabbitMQ
- **Context:** Evaluation endpoints (`POST /api/eval/conversations/{id}/messages`) must *"complete TMS write-back before returning when an action requires it"*, and existing `OutboxService` already persists durable write state in PostgreSQL.
- **Decision:** Python communicates with Rust over synchronous internal HTTP (`reqwest` / `httpx`); do **not** introduce Kafka, RabbitMQ, or external message brokers.
- **Rationale:**
  - Synchronous call-and-reconcile is required by `/api/eval/*` and live customer confirmations.
  - Adding Kafka/RabbitMQ adds operational complexity, serialization lag, and broker failure modes without solving any real bottleneck at Dellivery's current 30 req/min/key TMS constraint.

---

## ADR-004: Retry & Idempotency Ownership Split
- **Context:** Dellivery TMS allows overwriting `POST /reattempt` calls if different `Idempotency-Key` values are sent, and penalizes couriers for duplicate bookings.
- **Decision:**
  - **Python owns** deterministic `operation_identity`, UUIDv5 `Idempotency-Key` generation, per-AWB locking, `tms_write_outbox` persistence, and ambiguous write reconciliation (`GET /v1/shipments/{awb}`).
  - **Rust owns** bounded `429 Retry-After` + `5xx` retries for **reads**, pre-mutation `429` retries for **writes** using the **exact supplied `Idempotency-Key`**, and returning `AMBIGUOUS_WRITE` (`502`/`504`) whenever a write's outcome is uncertain.
- **Rationale:** Rust never invents keys and never hides write uncertainty; a Rust crash or timeout always triggers Python's deterministic outbox reconciliation rather than a false success.

---

## ADR-005: Per-Tenant Priority Rate Limiting (Single-Replica Memory vs. Redis Coordinator)
- **Context:** TMS enforces `30 req/min` per API key. In Python today, `PriorityRateLimiter` is in-process (`app.state.tms_rate_limiters`).
- **Decision:** Default `tms-gateway` to an in-memory `DashMap<TenantKeyHash, PrioritySlidingWindow>` targeting `25 req/min` (`HIGH` priority reserving `3` slots over `LOW` polling), behind an async `RateLimiter` trait so Redis Lua coordination can be swapped in if >1 `tms-gateway` replica is deployed.
- **Rationale:** Running 1 Rust `tms-gateway` instance lets multiple Python FastAPI workers share one centralized rate limiter immediately with zero extra infrastructure. If HA requires multiple Rust replicas, Redis Lua keeps the 25-rpm budget globally accurate.

---

## ADR-006: Forwarded `X-TMS-API-Key` + Internal `X-Gateway-Token` Auth
- **Context:** `/api/eval/conversations` supplies arbitrary tenant `tms_api_key` values per request, while normal ops use configured `TMS_API_KEY`.
- **Decision:** Python authenticates to Rust using `X-Gateway-Token` (`GATEWAY_SHARED_SECRET`) and forwards the active tenant key via `X-TMS-API-Key` (never logged or persisted by Rust).
- **Rationale:** Avoids storing tenant credentials in two places, supports dynamic multi-tenant evaluation seamlessly, and prevents unauthorized access to the internal gateway port.

---

## ADR-007: Feature-Flagged Python Adapter (`TMS_GATEWAY_MODE=python|rust`)
- **Context:** Migration must preserve all existing functionality, tests, and APIs with instant reversibility.
- **Decision:** Wrap outbound calls behind a clean Python interface switched by `TMS_GATEWAY_MODE`, keeping the existing `HTTPX` `TmsClient` intact during rollout.
- **Rationale:** Enables side-by-side contract testing, 300-case parity verification, benchmarking, and <10-second rollback without touching domain code or database schemas.
