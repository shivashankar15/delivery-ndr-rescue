# Hybrid Python/Rust Migration Plan

**Principle:** Strangler-fig incremental extraction with zero domain/API breakage, explicit behavioral parity verification, instant single-environment-variable rollback, and zero unverified claims.

---

## 1. Phased Implementation & Migration Sequence

### Phase A — Build Standalone Rust `tms-gateway/` Service (Reversible: Zero Python Impact)
- **Scope:** Create `tms-gateway/` crate (`Cargo.toml`, `src/main.rs`, `src/config.rs`, `src/auth.rs`, `src/rate_limit.rs`, `src/tms_client.rs`, `src/routes.rs`, `src/errors.rs`, `src/metrics.rs`, `Dockerfile`).
- **Verification:** Rust `cargo test` using `wiremock` covering:
  - Dual-secret constant-time `X-Gateway-Token` rotation (`GATEWAY_SHARED_SECRET` + `GATEWAY_SHARED_SECRET_NEXT`) and `401 GATEWAY_AUTH` on invalid tokens.
  - Upstream `401`/`403` mapped to `UPSTREAM_AUTH` (`0` retries) and incremented `tms_gateway_auth_errors_total{scope="upstream"}`.
  - Per-tenant (`sha256(X-TMS-API-Key)`) `25 rpm` priority sliding-window limiter (`HIGH` vs `LOW` reservation), `5m` idle eviction, and **Startup Warm-Up Window** (`15s` `LOW` hold + `12 rpm` `60s` warm-up cap).
  - `429 Retry-After` cooldown clamping (`[1s..60s]`), propagation across concurrent callers, and fast-fail when `paused_until` exceeds remaining bounded request deadline.
  - Read `5xx` bounded retries (`max_retries=2`, `25s` total deadline).
  - **Write `5xx` zero-retry rule:** first upstream `5xx` on any `POST` returns `502 AMBIGUOUS_WRITE` immediately (preserving exact `Idempotency-Key`, never blind-retrying).
  - **Write `429` configurable pre-mutation retry (`WRITE_RETRY_ON_429`)** with `Retry-After <= 5s` deadline check.
  - Pre-send connect/drain errors (`pre_send: true`) vs. post-send timeout (`504 AMBIGUOUS_WRITE`).
  - Independent `/healthz` vs. `/readyz` (stays `200 OK` when TMS fails temporarily; turns `503` on shutdown drain) + passive `GET /internal/v1/upstream-status`.
  - Bounded graceful shutdown (`SHUTDOWN_GRACE_SECONDS=12s` < Python `20s` write timeout) + queued request immediate `503 GATEWAY_DRAINING`.
  - Strict hashed-AWB logging (`awb_hash` via `LOG_HASH_SALT`) and low-cardinality `/metrics` verified in automated log/metric assertions.
- **Rollback:** Delete or ignore `tms-gateway/`; existing Python backend is untouched.

### Phase B — Introduce Python Gateway Adapter Behind Feature Flag (`TMS_GATEWAY_MODE`)
- **Scope:**
  - Define a `TmsGatewayPort` protocol matching existing `TmsClient` async methods (`get_ndr_page`, `get_ndr_by_awb`, `get_shipment`, `check_pincode`, `schedule_reattempt`, `update_address`, `switch_to_prepaid`, `confirm_rto`, `opt_out`).
  - Implement `RustGatewayTmsClient` with nested timeouts (`connect=1.5s`, `read=30.0s`, `write=20.0s`), `X-Request-Deadline-Ms` propagation, and strict failure mapping:
    - `httpx.ConnectError` / `ConnectTimeout` -> pre-send error (never marks `SUCCEEDED`, safe same-key handling).
    - `httpx.ReadTimeout` / `RemoteProtocolError` after write send -> `TmsAmbiguousWriteError`.
    - `UPSTREAM_AUTH` -> `TmsValidationError(error_code="UPSTREAM_AUTH")` (plus alert log/human review).
    - `AMBIGUOUS_WRITE` -> `TmsAmbiguousWriteError` -> triggers existing `OutboxService._reconcile_ambiguous_write()`.
  - Ensure `OutboxService` safely handles `TmsRateLimitError` / pre-send `TmsTransientError` without prematurely crashing customer turns or marking `SUCCEEDED`.
  - Keep existing `TmsClient` (`DirectPythonTmsClient`) as default (`TMS_GATEWAY_MODE=python`).
  - **Zero changes** to `ConversationOrchestrator` state logic, `OutboxService` reconciliation invariant, `NdrPoller`, `ReminderWorker`, `/api/eval/*` schemas, `/api/ops/*` schemas, or Next.js frontend.
- **Rollback:** Keep `TMS_GATEWAY_MODE=python` (default).

### Phase C — Docker Compose & Contract Parity Verification
- **Scope:**
  - Add `tms-gateway` service to `docker-compose.yml` (`expose: ["8080"]`, `stop_grace_period: 15s`, `SHUTDOWN_GRACE_SECONDS=12`, `GATEWAY_SHARED_SECRET`, `LOG_HASH_SALT`, `TMS_BASE_URL`, `TMS_RATE_LIMIT_PER_MINUTE=25`, `healthcheck: /readyz`).
  - Keep `backend/app/api/routes/health.py` `/readyz` semantics aligned: when `TMS_GATEWAY_MODE=rust`, probe `tms-gateway/readyz` (so temporary upstream TMS degradation surfaces in telemetry/upstream status without falsely killing gateway container readiness).
- **Verification Gate Before Cutover:**
  1. All existing backend unit & failure-injection tests pass under both `TMS_GATEWAY_MODE=python` and `TMS_GATEWAY_MODE=rust` (with documented write-`5xx` behavioral delta: Rust delegates `5xx` write recovery directly to `OutboxService._reconcile_ambiguous_write()` instead of blind 5x in-client retry).
  2. Live Dellivery TMS sandbox integration test (`tests/test_sandbox_integration.py`) passes end-to-end with `TMS_GATEWAY_MODE=rust`.
  3. 300-case evaluation benchmark (`backend/app/evaluation/runner.py`) matches baseline parity through the Rust Gateway adapter.
  4. Side-by-side latency, memory, and cold-restart burst benchmark recorded under simulated `429`/`5xx` and concurrent polling load.

### Phase D — Cutover to `TMS_GATEWAY_MODE=rust`
- **Scope:** Switch default `TMS_GATEWAY_MODE=rust` in deployment config while retaining `TmsClient` (`python` adapter) for one release cycle.
- **Rollback:** Set `TMS_GATEWAY_MODE=python` and restart `backend` (< 10 seconds, zero DB migration rollback needed).

### Phase E — Multi-Instance Gateway Scaling (Conditional, Only If Needed)
- **Trigger:** Deploy only if a single Rust Gateway replica saturates CPU/memory, HA requires >=2 active `tms-gateway` instances, or rate-limit persistence across restarts becomes a hard SLA requirement.
- **Scope:** Enable `RATE_LIMIT_BACKEND=redis` (atomic Lua sliding window + persistent `paused_until` cooldown keyed by `tms_rl:{tenant_hash}` / `tms_cd:{tenant_hash}`); zero Python protocol changes.
- **Rollback:** Scale `tms-gateway` back to 1 replica and switch `RATE_LIMIT_BACKEND=memory`.

---

## 2. Failure Scenarios & Expected System Behavior

| Failure Scenario | Boundary | Rust Gateway Action | Python Action | Resulting DB / TMS Guarantee |
|---|---|---|---|---|
| **Python cannot TCP-connect to Rust (`ConnectError`)** | **Pre-transmission** | Unavailable / starting | Raises pre-send error on write (never marks `SUCCEEDED`); read raises `TmsTransientError`. Keeps `IN_FLIGHT` or transitions cleanly on next turn / `reconcile_pending_outbox()` | Zero false-success; same `Idempotency-Key` reused on recovery |
| **Rust restarts mid-minute (in-memory limiter cleared)** | Restart cold-start | Boot `STARTUP_WARMUP_SECONDS=60` holds `LOW` polling for `15s` and paces tenants at `12 rpm` | `NdrPoller` resumes from `_next_page`; startup recovery reconciles `IN_FLIGHT` writes | Prevents post-restart `>30 rpm` spike against upstream TMS |
| **Upstream TMS temporarily down (`500` / unreachable)** | Dependency degradation | `/healthz` & `/readyz` stay `200 OK`; `upstream-status` reports `degraded`; writes return `AMBIGUOUS_WRITE` / `UPSTREAM_CONNECT_FAILED` | Reconciles or escalates `NEEDS_HUMAN_REVIEW`; `NdrPoller` keeps cursor | Container stays up to return structured errors instead of dropping sockets |
| **Upstream TMS returns `500` on `POST /reattempt`** | **Post-acceptance** | **0 retries**; returns `502 AMBIGUOUS_WRITE` immediately | `OutboxService._reconcile_ambiguous_write()` runs `GET /shipments/{awb}` -> retries once with **same** `Idempotency-Key` only if `NDR`, else `NEEDS_HUMAN_REVIEW` | Eliminates blind duplicate/overwriting retries on `5xx` |
| **Upstream TMS returns `429 Retry-After: 5`** | Rate limiter (pre-mutation) | Updates tenant `paused_until`; write retries max `1` time if deadline permits (`Retry-After <= 5s`), else `429 RATE_LIMITED` | Surfaces `TmsRateLimitError`; never marks write `SUCCEEDED` | Rate budget & caller deadlines both respected |
| **Upstream returns `401`/`403` on TMS call** | Auth error | Returns `401`/`403 UPSTREAM_AUTH` (`0` retries), increments `auth_errors_total{scope="upstream"}` | Maps to `UPSTREAM_AUTH` validation failure; triggers operator alert / human review | Broken credentials immediately isolated from data errors |
| **Rust receives `SIGTERM` with active write in flight** | Shutdown drain | `/readyz` -> `503`; aborts queued calls immediately (`503 GATEWAY_DRAINING`); drains active calls up to `12s` (`< 20s` Python write timeout) | Receives deterministic `200` or `AMBIGUOUS_WRITE`/`GATEWAY_DRAINING` before socket timeout | Shutdown never exceeds caller timeout budget |
| **Python `ReadTimeout` after Rust accepted write** | **Post-acceptance** | Continues bounded `15s` write execution; cannot undo already-sent write | Maps `httpx.ReadTimeout` -> **`TmsAmbiguousWriteError`** -> runs `GET /shipments/{awb}` | Zero silent dropped-write false negatives or duplicate bookings |

---

## 3. Testing Strategy

1. **Rust Unit & Wiremock Suite (`cargo test`):** Deterministic mock HTTP tests for all 8 endpoints, dual-secret auth rotation, `UPSTREAM_AUTH`, hashed AWB log assertions, zero write-`5xx` retries, `429` deadline fast-fail, startup warm-up pacing, `/healthz` vs `/readyz` during TMS outage, and drain-timeout behavior.
2. **Python Contract Parity Suite (`pytest`):** Run Python `OutboxService`, `NdrPoller`, `/api/ops/*`, and `/api/eval/*` suites against `TMS_GATEWAY_MODE=python` and `rust` (explicitly verifying pre-send `ConnectError` vs. post-send `ReadTimeout`/`AMBIGUOUS_WRITE` classification).
3. **Failure-Injection & Restart Chaos Tests:** Kill/restart `tms-gateway` mid-write and under active polling, verify warm-up cooldown prevents >`30 rpm` spikes, verify `SIGTERM` drains inside `12s`, and confirm `reconcile_pending_outbox()` recovers 100% accurately with zero duplicate bookings.
4. **Benchmarking (Before Claiming Speedups):** Measure p50/p95/p99 latency, RSS memory, and throughput under 50 concurrent eval requests + active polling for `python` vs `rust` modes and record observed numbers before claiming gains.

---

## 4. Rollback Plan

Every phase is reversible without schema changes or data loss:
1. **Runtime Toggle:** Change `TMS_GATEWAY_MODE=python` in `.env` and restart `backend` (`docker compose up -d backend`).
2. **Database Independence:** Rust owns zero database tables; rolling back never requires `alembic downgrade`.
3. **Outbox Continuity:** Because `Idempotency-Key` and `tms_write_outbox` remain solely in Python/PostgreSQL, any `IN_FLIGHT` or `PENDING` writes created while using Rust reconcile seamlessly through the Python `TmsClient` after rollback.
