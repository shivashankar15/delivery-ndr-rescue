# API Reference — Dellivery NDR Rescue Agent

## 1. Backend Service Health (`backend/app/api/routes/health.py`)
- `GET /healthz`: Process liveness + DB ping (`200 {"status": "ok", "database": "ok", "tms_gateway_mode": "...", "eval_endpoints_enabled": ...}`). Never blocked by background workers or upstream TMS outages.
- `GET /readyz`: Readiness check (`200` when PostgreSQL is reachable and, in `TMS_GATEWAY_MODE=rust`, local `tms-gateway` `/readyz` returns `200`; `503` otherwise). Independent of transient upstream CloudFront TMS outages.

## 2. Automated Evaluation Endpoints (`EVAL_ENDPOINTS_ENABLED=true`, Disabled in Production)
- `POST /api/eval/conversations`
  - Request: `{"awb": "<SHIPMENT_AWB>", "tms_api_key": "<TENANT_KEY>"}`
  - Response: `{"conversation_id": "<UUID>", "messages": [{"text": "..."}]}`
- `POST /api/eval/conversations/{id}/messages`
  - Request: `{"text": "<Customer message>"}`
  - Response: `{"messages": [{"text": "..."}]}` (completes required TMS write-backs before returning; preserves idempotency and multi-turn state).

## 3. Public Customer Web Chat (`backend/app/api/routes/chat.py`)
Decoupled from `OPS_API_KEY` and protected by per-IP sliding-window rate limiting (`PUBLIC_RATE_LIMIT_PER_MINUTE`, returning `429` + `Retry-After` when exceeded):
- `POST /api/chat/start`: `{ "awb": "...", "tms_api_key"?: "..." }` -> `ChatStartResponse` (`tms_api_key` override only permitted outside `APP_ENV=production`).
- `GET /api/chat/{conversation_id}`: Polls live message thread + `human_takeover` status so operator replies appear without exposing `/api/ops/*`.
- `POST /api/chat/{conversation_id}/messages`: `{ "text": "..." }` -> `ChatTurnResponse`.

## 4. TMS Webhook Ingestion (`backend/app/api/routes/webhooks.py`)
Enabled when `TMS_WEBHOOK_ENABLED=true`:
- `POST /api/webhooks/tms/ndr`
  - Header: `X-Webhook-Secret` (required and verified via `hmac.compare_digest` when configured; fail-closed `503` if unset in `APP_ENV=production`).
  - Body: `TmsNdrEvent` schema (`ndr_id`, `awb`, `brand`, `reason_code`, `attempt_no`, `payment_mode`, `cod_amount`, `customer`, `address`, `items`, `status`).
  - Behavior: Idempotent on `ndr_id` and `OptOut` suppression, rate-limited (`429`), logs `AuditLog("WEBHOOK_NDR_RECEIVED")`, optionally initiates outreach when `NDR_AUTO_OUTREACH_ENABLED=true`.

## 5. Operations Command Center APIs (`backend/app/api/routes/ops.py`)
Protected by `X-Ops-Key` / `Authorization: Bearer` when `OPS_API_KEY` is configured (mandatory in `APP_ENV=production`):
- `GET /api/ops/metrics`: Live PostgreSQL/SQLite counts + explicit `estimated_rto_savings_is_estimate` flag (`₹175` default).
- `GET /api/ops/shipments`: Server-side pagination, AWB search, filtering (`reason_code`, `state`, `brand`, `language`, `city`, `payment_mode`, `ownership`, `date_from`, `date_to`), sorting, masked customer identifiers (`******1521`).
- `GET /api/ops/shipments/{awb}` & `GET /api/ops/shipments/{awb}/timeline`: Shipment metadata, outbox attempts, chronological audit/message/NDR events.
- `GET /api/ops/conversations` & `GET /api/ops/conversations/{id}`: Paginated threads + structured draft slots, TMS action history, operator takeover state.
- `POST /api/ops/conversations/{id}/takeover` (`{"operator_id"}`), `POST .../release` (`{"operator_id"}`), `POST .../messages` (`{"operator_id", "text"}`).
- `GET /api/ops/brands` & `PUT /api/ops/brands/{brand_name}`: Brand-level `allowed_actions`, `tone`, `supported_languages`, `reminder_enabled`, `reminder_after_seconds`.
- Legacy `/api/ops/chat/start` and `/api/ops/chat/{id}/messages` retained under ops auth for operator sandbox simulation.

## 6. Rust Internal Gateway Endpoints (`tms-gateway`, Internal Port `8080`)
All `/internal/v1/*` routes require valid `X-Gateway-Token` and `X-TMS-API-Key` headers (write routes additionally enforce non-empty `Idempotency-Key` passed unmodified from Python):
- `GET /healthz`, `GET /readyz`, `GET /metrics`, `GET /internal/v1/upstream-status`
- `GET /internal/v1/ndr`, `GET /internal/v1/shipments/{awb}`, `GET /internal/v1/pincodes/{pincode}`
- `POST /internal/v1/shipments/{awb}/{reattempt|address|payment-mode|rto|opt-out}`
