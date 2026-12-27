# Deployment Guide — Dellivery NDR Rescue Agent

## 1. Docker Compose Topology (`docker-compose.yml`)
- **`db` (`postgres:16-alpine`):** Persistent volume `postgres_data`, internal port `5432`, host port **`5433`** (`5433:5432` to avoid host port `5432` conflicts), health check `pg_isready`.
- **`tms-gateway` (Rust `1.88-bookworm` -> `debian:bookworm-slim`):** Runs as non-root `appuser`, persistent volume `tms_gateway_state` (`/var/lib/tms-gateway/rate_limit_state.json`), exposed **only internally** on `dellivery_internal:8080` (`expose: ["8080"]`), `curl -fsS http://localhost:8080/readyz` health check, `stop_grace_period: 15s` (`SHUTDOWN_GRACE_SECONDS=12`).
- **`backend` (Python `3.11-slim`):** Runs `alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}`, `depends_on` both `db` (`service_healthy`) and `tms-gateway` (`service_healthy`), defaults to `TMS_GATEWAY_MODE=rust` + `TMS_GATEWAY_URL=http://tms-gateway:8080`, exposes port `8000`, `stop_grace_period: 25s`.
- **`frontend` (Node `22-alpine` standalone):** Next.js 15 standalone build (`output: "standalone"`), server-side Route Handlers (`/api/ops/[...path]`, `/api/chat/[...path]`) proxy same-origin browser requests to `BACKEND_INTERNAL_URL` and attach server-only `OPS_API_KEY` only on `/api/ops/*` (never exposed via `NEXT_PUBLIC_*`), `depends_on` `backend` (`service_healthy`), exposes port `3000`.

## 2. Launching Locally with Docker Compose
```powershell
Copy-Item .env.example .env
# Edit .env with your secrets (GATEWAY_SHARED_SECRET, PII_HASH_SALT, optional TMS_API_KEY / OPS_API_KEY)
docker compose config -q
docker compose up -d --build
```
Verify live stack health:
```powershell
docker compose ps
curl.exe -s http://localhost:8000/healthz
curl.exe -s http://localhost:8000/readyz
```

## 3. Running in Python-Only Mode (Fallback Without Rust)
```powershell
$env:TMS_GATEWAY_MODE="python"
docker compose up -d --build db backend frontend
```

## 4. Production Configuration Guardrails
Setting `APP_ENV=production` triggers strict startup validation (`Settings.validate_production_safety()`):
- `EVAL_ENDPOINTS_ENABLED` **must** be `false`.
- `OPS_API_KEY` **must** be non-empty.
- `PII_HASH_SALT` **must** not use the default development placeholder.
- `CORS_ORIGINS` **must** not contain `*`.
- When `TMS_GATEWAY_MODE=rust`, `GATEWAY_SHARED_SECRET` **must** be at least 16 characters and contain no default placeholder text.
- `POST /api/webhooks/tms/ndr` fails closed (`503`) in production if `TMS_WEBHOOK_SECRET` is unset.

## 5. Graceful Shutdown & Startup Behavior
1. On `SIGINT`/`SIGTERM`, `tms-gateway` marks `/readyz` draining (`503`), finishes in-flight requests within `12s`, and persists the per-tenant rate-limit snapshot (`rate_limit_state.json`).
2. `backend` stops `NdrPoller`, `ReminderWorker`, `OutboxRetryWorker`, and recovery loops, awaits task cancellation, and closes async HTTPX/SQLAlchemy pools cleanly.
3. On subsequent `backend` restart, `lifespan` runs startup recovery (`reconcile_pending_outbox()`) once `tms-gateway` passes `/readyz`, regardless of whether `NDR_POLLER_ENABLED` is `true` or `false`.
