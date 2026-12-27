# Rust Hybrid Architecture Decision Records (ADRs)

---

## ADR-001: Keep Python FastAPI as Primary Domain/AI/DB Backend; Extract Only TMS Gateway to Rust
- **Context:** Python FastAPI already implements the 12-state conversation machine, Gemini structured-JSON integration, deterministic policy engine, SQLAlchemy/Alembic persistence, outbox reconciliation, ops APIs, and 300-case evaluation harness.
- **Decision:** Keep all business logic, AI orchestration, database ownership, and HTTP APIs (`/api/ops/*`, `/api/eval/*`) in Python FastAPI; extract only outbound TMS HTTP communication, rate-limit coordination, retry/backoff, and response normalization into a Rust microservice.
- **Alternatives Considered:**
  - *Full Rust rewrite:* High risk, breaks velocity, loses mature `google-genai` / `SQLAlchemy` / `Alembic` ecosystem for zero business gain.
  - *Pure Python forever:* Works for single-process deployments, but multi-worker FastAPI splits `PriorityRateLimiter` across OS processes unless coordinated externally.
- **Consequences:** Zero disruption to existing domain logic or Next.js frontend; small internal HTTP hop (`<1ms` on local Docker network, to be benchmarked).

---

## ADR-002: Axum + Tokio + Reqwest + Serde + Tracing (and No SQLx)
- **Context:** Evaluating whether Rust `tms-gateway` should connect directly to PostgreSQL via `sqlx`.
- **Decision:** Build `tms-gateway` using **Axum, Tokio, Reqwest, Serde, and Tracing** as a **stateless** gateway without `sqlx` or direct DB access.
- **Rationale:**
  - Python + SQLAlchemy + Alembic already own the 8-table schema and `tms_write_outbox`. Giving Rust direct DB access via `sqlx` would create two sources of truth, duplicate schema definitions, and split migration governance.
  - Outbound rate-limit windows (`60s` sliding window) are ephemeral operational state; keeping them in memory (or Redis if multi-replica) avoids polluting PostgreSQL with high-frequency churn.
- **Reversibility:** If future requirements demand persistent audit logs or webhook buffering inside Rust, `sqlx` can be added strictly to Rust-owned tables later.

---

## ADR-003: Synchronous Internal HTTP Gateway Without Kafka or RabbitMQ
- **Context:** Evaluation endpoints (`POST /api/eval/conversations/{id}/messages`) must complete TMS write-back before returning when an action requires it, and existing `OutboxService` already persists durable write state in PostgreSQL.
- **Decision:** Python communicates with Rust over synchronous internal HTTP (`reqwest` / `httpx`); do **not** introduce Kafka, RabbitMQ, or external message brokers.
- **Rationale:**
  - Synchronous call-and-reconcile is required by `/api/eval/*` and live customer confirmations.
  - Adding Kafka/RabbitMQ adds operational complexity, serialization lag, and broker failure modes without solving any real bottleneck at Dellivery's current 30 req/min/key TMS constraint.

---

## ADR-004 (Amended Rev 2): Strict Retry Ownership Split — Zero Write Retries on `5xx`, Outbox Reconciliation, & `429` Assumption
- **Context:** Original ADR-004 allowed Rust to handle bounded retries broadly, while existing Python [`TmsClient._request`](../../backend/app/integrations/tms_client.py#L280-L301) actually retries **both reads and writes** up to 5 times on HTTP `5xx` before raising `TmsAmbiguousWriteError` (only failing fast on `TimeoutException`/`TransportError`). Because Dellivery TMS penalizes duplicate courier bookings and HTTP `5xx` from upstream or its CDN/proxy can occur *after* upstream mutation committed, blind `5xx` write retries inside the transport gateway are unsafe and wasteful.
- **Decision (Amended):**
  - **Python owns** deterministic `operation_identity`, UUIDv5 `Idempotency-Key` generation, per-AWB locking, `tms_write_outbox` persistence, and ambiguous write reconciliation (`GET /v1/shipments/{awb}`).
  - **Rust owns** bounded `429 Retry-After` + `5xx`/timeout retries for **reads (`GET`)** (`max_retries=2`, `25s` deadline).
  - **Rust MUST NOT blindly retry writes (`POST`) after HTTP `5xx` or post-send timeouts:** any `5xx` or post-transmission drop/timeout on a write returns **`AMBIGUOUS_WRITE`** (`502`/`504`) immediately on attempt 1 so Python `OutboxService._reconcile_ambiguous_write()` resolves exact TMS state first.
  - **Pre-mutation `429` write retries:** Rust may perform at most `1` same-key retry on `429 Retry-After` (`<= 5s` inside a `15s` write deadline, toggleable via `WRITE_RETRY_ON_429=true|false`) explicitly conditioned on the **API contract assumption that upstream TMS rejects rate-limited requests at middleware ingress before any shipment mutation**.
  - **Pre-send vs. post-acceptance boundary:** Failures before transmission (`httpx.ConnectError` to Rust, Rust `GATEWAY_AUTH`, `GATEWAY_DRAINING`, or Rust -> TMS `ConnectTimeout`) are classified separately from post-transmission uncertainty (`AMBIGUOUS_WRITE`), and neither layer may report `SUCCEEDED` without confirmed TMS evidence.
- **Rationale for Amendment:** Eliminates blind `5xx` write retries present in legacy Python `TmsClient._request`, aligns failure classification to exact TCP/HTTP transmission boundaries, and guarantees deterministic outbox reconciliation.

---

## ADR-005 (Amended Rev 2): Per-Tenant Priority Rate Limiting, Startup Warm-Up Cooldown & `429` Handling
- **Context:** TMS enforces `30 req/min` per API key. In-memory rate-limit sliding windows and active `paused_until` cooldown timestamps stored in Rust RAM are lost if `tms-gateway` restarts mid-minute, risking a cold-start burst that exceeds `30 req/min`.
- **Decision (Amended):**
  - Default `tms-gateway` to an in-memory `DashMap<TenantKeyHash, PrioritySlidingWindow>` targeting `25 req/min` (`HIGH` reserving `3` slots over `LOW` polling) with automatic `5-minute` idle tenant bucket eviction and clamped `429 Retry-After` cooldowns (`[1s..60s]`) checked against remaining caller deadlines (fast-fail `429` if cooldown exceeds remaining deadline).
  - Add a **Startup Warm-Up Window (`STARTUP_WARMUP_SECONDS=60s`)** in memory mode: hold `LOW` polling for `STARTUP_LOW_HOLD_SECONDS=15s` on boot and pace per-tenant requests at `STARTUP_WARMUP_RPM=12` (`<= 4` requests per `15s` slice) across the first `60s` so post-restart traffic cannot overshoot residual pre-restart quota.
  - Retain the async `RateLimiter` trait so Redis Lua coordination (`RATE_LIMIT_BACKEND=redis`) can be enabled if >1 Rust replica is deployed or persistent restart cooldowns are required.
- **Rationale for Amendment:** Preserves the zero-Redis single-replica default while mitigating cold-restart rate-limit amnesia cleanly.

---

## ADR-006 (Amended Rev 2): Forwarded `X-TMS-API-Key`, Dual-Secret Internal Rotation, `UPSTREAM_AUTH`, Hashed AWBs & Safe Metrics
- **Context:** Original ADR-006 covered single `GATEWAY_SHARED_SECRET` and forwarded `X-TMS-API-Key`, mapped upstream `401`/`403` into `VALIDATION`, and permitted plaintext `awb` in Rust logs.
- **Decision (Amended):**
  - Support **zero-downtime dual-secret rotation** (`GATEWAY_SHARED_SECRET` + `GATEWAY_SHARED_SECRET_NEXT`) verified in constant time.
  - Classify upstream `401`/`403` distinctly as **`UPSTREAM_AUTH`** (`0` retries, dedicated alert counter) rather than shipment `VALIDATION` errors (`400`/`422`).
  - Forbid plaintext AWBs, pincodes, phones, addresses, and tokens in Rust logs and Prometheus metrics: log `awb_hash = sha256(LOG_HASH_SALT + ":" + awb)[:16]` on route templates (`/internal/v1/shipments/:awb`) and restrict `GET /metrics` strictly to low-cardinality operational labels.
- **Rationale for Amendment:** Prevents secret-rotation outages, avoids hiding credential failures inside data-validation noise, and eliminates AWB correlation PII leakage from centralized gateway logs and metrics.

---

## ADR-007: Feature-Flagged Python Adapter (`TMS_GATEWAY_MODE=python|rust`)
- **Context:** Migration must preserve all existing functionality, tests, and APIs with instant reversibility.
- **Decision:** Wrap outbound calls behind a clean Python interface (`TmsGatewayPort`) switched by `TMS_GATEWAY_MODE`, keeping the existing `HTTPX` `TmsClient` intact during rollout.
- **Rationale:** Enables side-by-side contract testing, 300-case parity verification, benchmarking, and <10-second rollback without touching domain code or database schemas.

---

## ADR-008: Separation of Gateway Readiness from Upstream TMS Health & Nested Timeout/Shutdown Budgets
- **Context:** Checking upstream TMS synchronously inside `/readyz` turns temporary upstream blips into HTTP `503` readiness failures that eject healthy gateway containers from rotation and waste `30 rpm` quota; unbounded retry loops or overly long shutdown grace periods (`SHUTDOWN_GRACE_SECONDS=20s` vs `20s` write timeout) risk dropping active caller sockets before clean cancellation.
- **Decision:**
  - Keep `GET /healthz` purely process-local and `GET /readyz` strictly internal (`config + pool + rate_limiter_backend + !draining`), reporting upstream TMS condition passively via `upstream_tms_status` and `GET /internal/v1/upstream-status` without causing `503` on temporary TMS outages.
  - Enforce nested bounded budgets: upstream connect (`2s`), per-attempt (`8s` read / `10s` write), gateway total deadline (`25s` read / `15s` write, intersected with `X-Request-Deadline-Ms`), Python client timeout (`30s` read / `20s` write), and graceful shutdown (`SHUTDOWN_GRACE_SECONDS=12s` for active in-flight calls while queued pre-send calls fail fast with `503 GATEWAY_DRAINING`).
- **Rationale:** Keeps the gateway operational to return deterministic structured errors during upstream instability and guarantees clean deadline-bounded cancellation and shutdowns before caller sockets expire.
