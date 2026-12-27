# Hybrid Python/Rust Migration Plan

**Principle:** Strangler-fig incremental extraction with zero behavior change, full test parity at every stage, and instant single-environment-variable rollback.

---

## 1. Phased Implementation & Migration Sequence

### Phase A — Build Standalone Rust `tms-gateway/` Service (Reversible: Zero Python Impact)
- **Scope:** Create `tms-gateway/` crate (`Cargo.toml`, `src/main.rs`, `src/config.rs`, `src/auth.rs`, `src/rate_limit.rs`, `src/tms_client.rs`, `src/routes.rs`, `src/errors.rs`, `Dockerfile`).
- **Verification:** Rust `cargo test` using `wiremock` covering:
  - Constant-time `X-Gateway-Token` enforcement (`401` on bad/missing token).
  - Per-tenant (`sha256(X-TMS-API-Key)`) `25 rpm` priority sliding-window limiter (`HIGH` vs `LOW` reservation).
  - `429 Retry-After` cooldown propagation across concurrent callers.
  - `5xx` exponential backoff with jitter on reads.
  - Write timeouts / `5xx` returning `AMBIGUOUS_WRITE` while preserving exact `Idempotency-Key` (never mutating or regenerating keys).
  - `422` (`SUNDAY`, `BAD_PINCODE`, `BAD_DATE`, `BAD_SLOT`) pass-through and `GET /pincodes/{pin}` `404 -> {valid: false, serviceable: false}` normalization.
  - PII-free `tracing` log output verified in test assertions.
- **Rollback:** Delete or ignore `tms-gateway/`; existing Python backend is untouched.

### Phase B — Introduce Python Gateway Adapter Behind Feature Flag (`TMS_GATEWAY_MODE`)
- **Scope:**
  - Define a `TmsGatewayPort` protocol matching existing `TmsClient` async methods (`get_ndr_page`, `get_ndr_by_awb`, `get_shipment`, `check_pincode`, `schedule_reattempt`, `update_address`, `switch_to_prepaid`, `confirm_rto`, `opt_out`).
  - Implement `RustGatewayTmsClient` calling `http://tms-gateway:8080/internal/v1/*` and mapping gateway error envelopes back to existing `TmsValidationError`, `TmsRateLimitError`, `TmsTransientError`, and `TmsAmbiguousWriteError`.
  - Keep existing `TmsClient` (`DirectPythonTmsClient`) as default (`TMS_GATEWAY_MODE=python`).
  - Update `eval.py`, `ops.py`, and `main.py` factory helper to return `RustGatewayTmsClient` when `TMS_GATEWAY_MODE=rust`.
  - **Zero changes** to `ConversationOrchestrator`, `OutboxService`, `NdrPoller`, `ReminderWorker`, `/api/eval/*` schemas, `/api/ops/*` schemas, or Next.js frontend.
- **Rollback:** Keep `TMS_GATEWAY_MODE=python` (default).

### Phase C — Docker Compose & Contract Parity Verification
- **Scope:**
  - Add `tms-gateway` service to `docker-compose.yml` with internal network exposure (`8080`), `GATEWAY_SHARED_SECRET`, `TMS_BASE_URL`, `TMS_RATE_LIMIT_PER_MINUTE=25`, and `healthcheck: /healthz`.
  - Update `backend` service `depends_on` (`db: service_healthy`, `tms-gateway: service_healthy`) only when Rust mode is enabled (or start `tms-gateway` alongside `backend`).
  - Update `/readyz` in `backend/app/api/routes/health.py` to probe `tms-gateway/readyz` when `TMS_GATEWAY_MODE=rust`.
- **Verification Gate Before Cutover:**
  1. All 32+ backend unit & failure-injection tests pass under both `TMS_GATEWAY_MODE=python` and `TMS_GATEWAY_MODE=rust`.
  2. Live Dellivery TMS sandbox integration test (`tests/test_sandbox_integration.py`) passes end-to-end with `TMS_GATEWAY_MODE=rust`.
  3. 300-case evaluation benchmark (`backend/app/evaluation/runner.py`) passes 300/300 through the Rust Gateway adapter.
  4. Side-by-side latency & memory benchmark comparing `python` vs `rust` modes under simulated `429`/`5xx` and concurrent polling load.

### Phase D — Cutover to `TMS_GATEWAY_MODE=rust`
- **Scope:** Switch default `TMS_GATEWAY_MODE=rust` in `.env` / deployment manifests while retaining `TmsClient` (`python` adapter) for one release cycle.
- **Rollback:** Set `TMS_GATEWAY_MODE=python` and restart `backend` (< 10 seconds, zero DB migration rollback needed).

### Phase E — Multi-Instance Gateway Scaling (Conditional, Only If Needed)
- **Trigger:** Deploy only if a single Rust Gateway replica saturates CPU/memory or HA requires >=2 active `tms-gateway` instances.
- **Scope:** Add Redis `RateLimiter` implementation (atomic Lua sliding window per `sha256(tms_api_key)`) behind Rust's `RateLimiter` trait; no application protocol changes.
- **Rollback:** Scale `tms-gateway` back to 1 replica and switch `RATE_LIMIT_BACKEND=memory`.

---

## 2. Failure Scenarios & Expected System Behavior

| Failure Scenario | Rust Gateway Action | Python Action | Resulting DB / TMS Guarantee |
|---|---|---|---|
| **Rust Gateway process crashes / unreachable** | Container orchestrator restarts on `/healthz` failure | `RustGatewayTmsClient` catches `httpx.ConnectError`/`TimeoutException` -> raises `TmsAmbiguousWriteError` on writes, `TmsTransientError` on reads | No silent false-success! Outbox remains `IN_FLIGHT` or `NEEDS_HUMAN_REVIEW`; startup `reconcile_pending_outbox()` heals once Rust recovers |
| **Upstream TMS returns `500` on `POST /reattempt`** | Returns `502 {category: "AMBIGUOUS_WRITE"}` without inventing a new key | `OutboxService._reconcile_ambiguous_write()` calls `GET /internal/v1/shipments/{awb}` -> retries once with **same** `Idempotency-Key` only if `NDR`, else `NEEDS_HUMAN_REVIEW` | Zero duplicate courier bookings |
| **Upstream TMS returns `429 Retry-After: 5`** | Pauses tenant bucket for 5s across all `HIGH`/`LOW` callers; retries if within budget or returns `429 RATE_LIMITED` | `NdrPoller` preserves `_next_page` cursor; live ops surface retryable error | Rate budget respected across all workers |
| **Python cancels / client disconnects mid-write** | Tokio drops handler or drains gracefully; upstream write may or may not land | Outbox row stays `IN_FLIGHT` in PostgreSQL | Next turn or `reconcile_pending_outbox()` reconciles exact TMS state via `GET` |
| **Bad `X-Gateway-Token`** | Rejects `401 GATEWAY_AUTH` immediately | Logs sanitized error, never retries | Unauthorized internal access blocked |

---

## 3. Testing Strategy

1. **Rust Unit & Wiremock Suite (`cargo test`):** Deterministic mock HTTP tests for all 8 endpoints, header forwarding, `Idempotency-Key` invariance, `429`/`5xx`/timeout matrices, and PII log filtering.
2. **Python Contract Parity Suite (`pytest`):** Run the same Python `OutboxService`, `NdrPoller`, and `/api/eval/*` test suite against both `TMS_GATEWAY_MODE=python` and a live/mocked `tms-gateway`.
3. **Failure-Injection & Chaos Tests:** Kill `tms-gateway` mid-write, inject `ReadTimeout` on `POST /address` and `POST /reattempt`, verify `reconcile_pending_outbox()` recovers 100% accurately with zero duplicate bookings.
4. **Benchmarking (Before Claiming Speedups):** Measure p50/p95/p99 latency, RSS memory, and throughput under 50 concurrent eval requests + active polling for `python` vs `rust` modes and record observed numbers in `docs/`.

---

## 4. Rollback Plan

Every phase is reversible without schema changes or data loss:
1. **Runtime Toggle:** Change `TMS_GATEWAY_MODE=python` in `.env` and restart `backend` (`docker compose up -d backend`).
2. **Database Independence:** Rust owns zero database tables; rolling back never requires `alembic downgrade`.
3. **Outbox Continuity:** Because `Idempotency-Key` and `tms_write_outbox` remain solely in Python/PostgreSQL, any `IN_FLIGHT` or `PENDING` writes created while using Rust reconcile seamlessly through the Python `TmsClient` after rollback.
