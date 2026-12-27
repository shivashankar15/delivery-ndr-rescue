# Final Technical & Security Audit Report — Dellivery NDR Rescue Agent

**Date:** 2026-12-27 | **Scope:** Phases 1–4 Complete Repository Audit

---

## 1. Executive Summary
A comprehensive release-hardening audit was executed across `backend/`, `frontend/`, `alembic/`, `docker-compose.yml`, and `.env.example`. Critical and high-priority reliability, concurrency, and security gaps were fixed and verified via automated unit/contract tests (31/31 passing at Phase 4 completion; expanded to **32/32** passing with `test_eval_contract_full_matrix` in Phase 5, plus 1/1 live Dellivery TMS sandbox integration test = 33 total tests) and Next.js production builds.

---

## 2. Audit Findings & Resolutions

### CRITICAL
- **C1 — Concurrent Confirmation Race on Same Conversation (`backend/app/agents/orchestrator.py`):**
  - *Risk:* Two simultaneous requests to `/messages` (e.g., duplicate webhook/eval retries) could both read `AWAITING_FINAL_CONFIRMATION` before either committed `RESOLVED`.
  - *Fix:* Added per-conversation `asyncio.Lock` (`_CONV_LOCKS[conversation_id]`) wrapping `_handle_customer_turn_locked`, complementing the per-AWB lock and DB uniqueness constraints in `OutboxService`. Verified via concurrent `asyncio.gather` test (`test_scenario_d_and_e_duplicate_and_concurrent_confirmations`).

### HIGH
- **H1 — Crash / Restart Recovery for Pending & In-Flight Outbox Operations (`backend/app/services/outbox_service.py`, `backend/app/main.py`):**
  - *Risk:* If the server restarted while `tms_write_outbox` was `PENDING` or `IN_FLIGHT`, or after a TMS write succeeded before `Conversation.state` updated from `ACTION_PENDING`, records remained stuck.
  - *Fix:* Implemented `OutboxService.reconcile_pending_outbox()`, executed automatically on startup in `main.py`, reconciling `PENDING`/`IN_FLIGHT` rows via `GET /v1/shipments/{awb}` and syncing `ACTION_PENDING` conversations. Verified in `test_scenario_f_and_g_outbox_crash_and_local_sync_recovery`.
- **H2 — Unauthenticated Ops Endpoints & Unsafe Production Defaults (`backend/app/api/routes/ops.py`, `backend/app/core/config.py`):**
  - *Risk:* `/api/ops/*` had no deployment access control and `production` mode did not block `EVAL_ENDPOINTS_ENABLED=true`, default `PII_HASH_SALT`, or wildcard `CORS_ORIGINS=*`.
  - *Fix:* Added `OPS_API_KEY` verification (`X-Ops-Key` or `Authorization: Bearer`) on `/api/ops/*` when configured, and `Settings.validate_production_safety()` enforced at startup in `create_app`. Verified in `test_security_ops_auth_readyz_and_production_guardrails`.
- **H3 — Custom Runtime `Settings` Propagation in Eval & Metrics Routes (`backend/app/api/routes/eval.py`, `ops.py`, `health.py`):**
  - *Risk:* Routes calling `get_settings()` directly bypassed `app.state.settings` when custom configurations were injected.
  - *Fix:* Stored `app.state.settings = settings` in `create_app` and read it consistently across `eval.py`, `ops.py`, `health.py`, and `MetricsService`.

### MEDIUM
- **M1 — Readiness Check Missing Upstream TMS Probe (`backend/app/api/routes/health.py`):**
  - *Fix:* Added `GET /readyz` verifying both database `SELECT 1` and reachability of `TMS_BASE_URL` (returning `503` when degraded).
- **M2 — Same-Second Event Tie-Breaking in Shipment Timeline (`backend/app/services/timeline_service.py`):**
  - *Fix:* Added causal event priority ordering alongside `timestamp` so `NDR_CREATED -> NDR_DETECTED -> CONVERSATION_STARTED -> MESSAGE_* -> TMS_*` always render in exact causal sequence.
- **M3 — Queue Table Horizontal Clipping at 1440px (`frontend/app/shipments/page.tsx`):**
  - *Fix:* Tightened cell spacing and truncation so all 11 columns fit cleanly at 1440×900 without clipping the `Resolution` column.

### LOW (Documented / Deferred)
- **L1 — In-Memory Eval Key Registry (`app.state.eval_tms_keys`):** In multi-worker Gunicorn/Uvicorn deployments (`--workers > 1`), an eval conversation started on Worker A and continued on Worker B would require shared storage (Redis/encrypted DB column) or single-worker execution.
- **L2 — In-Process `asyncio.Lock` Scope:** Across multiple horizontal container replicas, `OutboxService` relies on PostgreSQL `SELECT ... FOR UPDATE` + `UNIQUE(operation_identity)` for cross-process safety; `_CONV_LOCKS` is single-process.

---

## 3. Security Audit Checklist
| Control | Status | Notes |
|---|---|---|
| No secrets in workspace / Git | Verified | `.env` not created/committed; `.env.example` contains placeholders only |
| API keys redacted in logs | Verified | `PiiRedactingFormatter` masks `tms_api_key`, `gemini_api_key`, `authorization` |
| Phone numbers masked in Ops UI | Verified | `ShipmentQueueItem` & `ShipmentDetailResponse` expose `******XXXX` only |
| PII excluded from LLM prompts | Verified | `GeminiNluProvider` scrubs phones and omits stored names/addresses |
| `STOP` suppression across restarts | Verified | Persisted in `opt_outs` + `shipments.opted_out` + TMS `POST /opt-out` |
| Human takeover AI suppression | Verified | Enforced in `ConversationOrchestrator` before NLU/reply |
| Eval endpoints gated | Verified | Disabled by default (`EVAL_ENDPOINTS_ENABLED=false`); `404` when off |
| Production CORS & Ops auth | Verified | `validate_production_safety()` blocks `*` CORS and empty `OPS_API_KEY` |

---

## 4. Environment & Infrastructure Blockers
- **PostgreSQL / Docker Desktop:** Docker CLI is installed, but the Docker Desktop engine daemon was not running on the host (`open //./pipe/docker_engine: The system cannot find the file specified`) and no local PostgreSQL server was installed. Therefore, PostgreSQL migrations (`0001`–`0003`) and PostgreSQL `FOR UPDATE` locking remain **unverified against a live PostgreSQL instance** (verified on SQLite async only).
- **Live Gemini API:** `GEMINI_API_KEY` is not configured in the environment. Malformed JSON fallback and PII scrubbing were verified via mocked unit tests; live Gemini API latency and token metrics remain **blocked pending a valid `GEMINI_API_KEY`**.
