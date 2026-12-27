# Architecture Guide — Dellivery NDR Rescue Agent

## 1. Hybrid Microservice Design
Dellivery NDR Rescue cleanly separates **business orchestration & persistence** (Python FastAPI) from **outbound TMS HTTP transport & rate governance** (Rust Axum):

```mermaid
flowchart TB
    subgraph ClientTier["Client Channels"]
        OpsUI["Next.js Operations Console\n(/, /shipments, /conversations, /brands)"]
        CustChat["Customer Web Chat (/chat)\n& Eval Runner (/api/eval/*)"]
        TMSHook["TMS Webhook Push\nPOST /api/webhooks/tms/ndr"]
    end

    subgraph PythonApp["Python FastAPI Control Plane (:8000)"]
        Routers["API Routers\n(/api/ops, /api/chat, /api/webhooks, /api/eval, /healthz, /readyz)"]
        Orch["ConversationOrchestrator\n(12-state FSM, BrandConfig, NLU, Policy)"]
        OutboxSvc["OutboxService\n(UUIDv5 Idempotency, Per-AWB Lock, Reconciliation)"]
        Workers["Background Workers\nNdrPoller | OutboxRetryWorker | ReminderWorker"]
        Port["TmsGatewayPort\n(RustGatewayTmsClient | TmsClient)"]
    end

    subgraph Persistence["PostgreSQL 16 (5433:5432)"]
        PG[("9 Migrated Tables\nshipments, ndr_events, opt_outs, conversations,\nmessages, tms_write_outbox, audit_logs, brand_configs")]
    end

    subgraph RustGateway["Rust TMS Gateway (tms-gateway, Internal :8080)"]
        Auth["Constant-Time Dual-Secret Auth (X-Gateway-Token)"]
        RL["Per-Tenant Priority Rate Limiter (25 rpm)\n+ Startup Quarantine + Snapshot Persistence"]
        HttpClient["Bounded Reqwest Pool (Read retries only,\nZero 5xx Write Retries, Unshortened 429 Cooldown)"]
    end

    ExtTMS["Dellivery TMS API (CloudFront)"]

    OpsUI & CustChat & TMSHook --> Routers
    Routers --> Orch & OutboxSvc
    Orch --> OutboxSvc
    Workers --> OutboxSvc & Orch
    OutboxSvc & Workers --> Port
    Routers & OutboxSvc & Workers <-->|"Async SQLAlchemy 2.x"| PG
    Port -->|"TMS_GATEWAY_MODE=rust"| Auth --> RL --> HttpClient --> ExtTMS
    Port -.->|"TMS_GATEWAY_MODE=python"| ExtTMS
```

## 2. Responsibility Ownership
- **Python owns:** Conversation state transitions, multilingual detection & NLU orchestration (`GeminiNluProvider` / `DeterministicNluProvider`), IST date/Sunday & 6-digit pincode business policy checks, `BrandConfig` constraints, database transactions, deterministic `UUIDv5` idempotency keys (`operation_identity`), `TmsWriteOutbox` durability, periodic `OutboxRetryWorker` (`SELECT ... FOR UPDATE SKIP LOCKED`), ambiguous-write `GET` reconciliation, and human takeover.
- **Rust owns:** Outbound TMS connection pooling, priority queuing (`HIGH` customer confirmations > `LOW` bulk polling), `25 rpm` safety ceiling per tenant key, `60s` startup quarantine / snapshot recovery (`rate_limit_state.json`), unshortened upstream `Retry-After` enforcement, bounded per-request deadlines, `SIGTERM` draining (`SHUTDOWN_GRACE_SECONDS=12`), zero `5xx` write retries, `UPSTREAM_AUTH` (`401`/`403`) separation, AWB-hashed tracing, and `/metrics`.

## 3. Conversation State Machine (`ConversationState`)
`INITIATED` → `AWAITING_CUSTOMER` → `COLLECTING_SLOT` / `COLLECTING_ADDRESS` / `COLLECTING_LANDMARK` / `COLLECTING_PAYMENT_CONFIRMATION` → `AWAITING_FINAL_CONFIRMATION` → `ACTION_PENDING` → `RESOLVED` | `HUMAN_HANDOFF` | `CLOSED` | `OPTED_OUT`.

- When a confirmed mutation encounters a **pre-send gateway failure** or **`429 RATE_LIMITED`**, the outbox row remains `PENDING` with `attempts == 0` and `next_retry_at` set, and the conversation stays in `ACTION_PENDING` (not falsely marked `RESOLVED` or prematurely handed off). `OutboxRetryWorker` later executes the write with the **exact same `Idempotency-Key`** and promotes `ACTION_PENDING` → `RESOLVED`.
- When a mutation fails **post-send** (`5xx`, timeout, corrupt 2xx body -> `TmsAmbiguousWriteError`), `OutboxService` runs `GET /v1/shipments/{awb}` reconciliation before deciding whether a safe same-key retry is warranted or whether to escalate to `NEEDS_HUMAN_REVIEW` / `HUMAN_HANDOFF`.

## 4. Database Schema (Alembic `0001`–`0003`)
`shipments`, `ndr_events`, `opt_outs`, `conversations`, `messages`, `tms_write_outbox` (`uq_outbox_operation_identity`, `uq_outbox_idempotency_key`), `audit_logs`, `brand_configs`, and `alembic_version`.
