# System Architecture — Dellivery NDR Rescue Agent

## 1. High-Level Hybrid Architecture

Dellivery NDR Rescue uses a **hybrid Next.js 15 + Python FastAPI + Rust Axum + PostgreSQL 16** architecture that cleanly separates business orchestration and durable persistence from outbound TMS HTTP governance:

```mermaid
flowchart TB
    Browser["Browser Clients\n(Ops Console & Public /chat)"]

    subgraph Frontend["Next.js 15 Standalone Service (:3000)"]
        OpsProxy["/api/ops/[...path]\n(Injects server-only X-Ops-Key)"]
        ChatProxy["/api/chat/[...path]\n(Public, no admin secret)"]
    end

    subgraph Backend["Python FastAPI Service (:8000)"]
        APIRoutes["API Routers\n/api/ops | /api/chat | /api/webhooks | /api/eval | /healthz | /readyz"]
        Orch["ConversationOrchestrator\n12-state FSM, Multilingual NLU, Policy & BrandConfig"]
        Outbox["OutboxService\nUUIDv5 Idempotency, Per-AWB Lock, Reconciliation"]
        Workers["Background Workers\nNdrPoller | OutboxRetryWorker | ReminderWorker"]
        Port["TmsGatewayPort\n(RustGatewayTmsClient | Python TmsClient)"]
    end

    PG[("PostgreSQL 16 (:5432 / Host :5433)\nAlembic Migrations 0001-0003")]

    subgraph Gateway["Rust TMS Gateway Service (tms-gateway, Internal :8080)"]
        Auth["Constant-Time Dual-Secret Auth\n(X-Gateway-Token)"]
        RL["Per-Tenant Priority Rate Limiter\n25 rpm Ceiling + 60s Startup Quarantine + File Snapshot"]
        Outbound["Reqwest Client Pool\nBounded Deadlines, Zero 5xx Write Retries, Unshortened 429"]
    end

    TMS["Dellivery TMS API\n(30 req/min/key, random 5xx, 429 Retry-After)"]

    Browser -->|"Same-origin HTTPS"| OpsProxy & ChatProxy
    OpsProxy & ChatProxy -->|"Private Network\n(BACKEND_INTERNAL_URL)"| APIRoutes
    TMS -->|"Push (Optional)"| APIRoutes
    APIRoutes --> Orch & Outbox
    Orch --> Outbox
    Workers --> Outbox & Orch
    Outbox & Workers --> Port
    APIRoutes & Outbox & Workers <-->|"Async SQLAlchemy 2.x\nSELECT ... FOR UPDATE SKIP LOCKED"| PG
    Port -->|"TMS_GATEWAY_MODE=rust\nIdempotency-Key preserved"| Auth --> RL --> Outbound --> TMS
    Port -.->|"TMS_GATEWAY_MODE=python"| TMS
```

---

## 2. Data Model & Relationships

Database schema is managed by Alembic (`0001_initial_schema` → `0002_phase2_conversation_states` → `0003_phase3_ops_and_brands`) and owned exclusively by Python:

```mermaid
erDiagram
    shipments ||--o{ ndr_events : "awb"
    shipments ||--o{ conversations : "awb"
    shipments ||--o{ tms_write_outbox : "awb"
    shipments ||--o| opt_outs : "awb"
    ndr_events ||--o| conversations : "ndr_id (unique)"
    conversations ||--o{ messages : "conversation_id"
    conversations ||--o{ tms_write_outbox : "conversation_id (SET NULL)"

    shipments {
        string awb PK
        string brand
        string customer_phone_hash
        string masked_phone
        string payment_mode
        int cod_amount
        string tms_status
        bool opted_out
    }
    ndr_events {
        string ndr_id PK
        string awb FK
        string reason_code
        int attempt_no
        string tms_ndr_status
    }
    conversations {
        uuid id PK
        string ndr_id FK "UNIQUE"
        string awb FK
        string state "12 states"
        bool human_takeover
        bool reminder_sent
        string detected_language
    }
    messages {
        uuid id PK
        uuid conversation_id FK
        string sender "CUSTOMER|AI|HUMAN|SYSTEM"
        text content
        int turn_index
    }
    tms_write_outbox {
        uuid id PK
        uuid conversation_id FK
        string awb FK
        string action_type
        string operation_identity "UNIQUE"
        string idempotency_key "UNIQUE UUIDv5"
        string status "PENDING|IN_FLIGHT|SUCCEEDED|NEEDS_HUMAN_REVIEW|FAILED_VALIDATION"
        datetime next_retry_at
    }
    opt_outs {
        uuid id PK
        string awb "UNIQUE"
        string phone_hash
        bool tms_synced
    }
    brand_configs {
        uuid id PK
        string brand_name "UNIQUE"
        json allowed_actions
        bool reminder_enabled
        int reminder_after_seconds
    }
    audit_logs {
        uuid id PK
        string entity_type
        string entity_id
        string event_type
        json metadata_json
    }
```

---

## 3. Technology Choices & Architectural Trade-Offs

| Decision | Choice Made | Alternatives Considered | Rationale & Trade-Offs |
|---|---|---|---|
| **Business vs. Transport Split** | Python FastAPI (orchestration/AI/DB) + Rust Axum (`tms-gateway`) behind `TMS_GATEWAY_MODE=python\|rust` | Pure Python monolith vs. full Rust rewrite | Keeps Python's rapid AI/SQLAlchemy/Pydantic ecosystem while isolating strict rate limits (`25 rpm`), `429` cooldowns, zero `5xx` write retries, and bounded timeouts in memory-safe Rust (`~8.2 MB` RSS observed locally). Adds an internal HTTP hop (`+10 ms` mean loopback overhead measured) and a second service image to deploy. |
| **Durable Outbox & Worker** | PostgreSQL `tms_write_outbox` + `SELECT ... FOR UPDATE SKIP LOCKED` + periodic `OutboxRetryWorker` | Kafka / RabbitMQ / Redis Streams | Avoids operating extra broker infrastructure while guaranteeing transactional consistency between conversation state and TMS mutations (`UUIDv5` idempotency keys, unambiguous reconciliation via `GET /shipments/{awb}`). Scales well on PostgreSQL; would revisit if throughput grows to thousands of writes/sec. |
| **NDR Discovery Strategy** | Primary paginated `NdrPoller` + idempotent `POST /api/webhooks/tms/ndr` | Webhooks only | TMS webhook events can be missed or replayed and `address`/`payment-mode`/`opt-out` leave TMS `ndr.status="open"`. Polling provides complete reconciliation while webhooks lower latency when configured. |
| **AI + Deterministic Hybrid** | `GeminiNluProvider` (`gemini-2.5-flash` JSON) wrapped in deterministic safety gates + `DeterministicNluProvider` fallback | Pure unconstrained LLM agent | Prevents prompt injection or model hallucination from issuing unconfirmed TMS writes, violating `STOP`, or promising discounts/refunds, while keeping 100% continuity if `GEMINI_API_KEY` is absent or unavailable. Less open-ended than an unconstrained chat model when `GEMINI_API_KEY` is unset. |
| **Frontend API Security** | Next.js server-side proxy (`/api/ops/[...path]`, `/api/chat/[...path]`) | Browser calls directly with `NEXT_PUBLIC_OPS_API_KEY` | Keeps `OPS_API_KEY` strictly on the Next.js server so admin credentials never enter client JS bundles, removes build-time `NEXT_PUBLIC_API_BASE_URL` lock-in, and routes over private networking (`BACKEND_INTERNAL_URL`). Requires `frontend` and `backend` to share private network access. |
| **Rate-Limit Coordination** | Per-tenant in-memory `DashMap` + disk snapshot (`rate_limit_state.json`) + `60s` startup quarantine | Redis-backed distributed rate limiter | Zero external dependency for single-replica deployment while preventing post-crash burst violations. Multi-replica `tms-gateway` scaling remains deferred until Redis coordination is added (documented in [`docs/architecture/rust-architecture-decisions.md`](docs/architecture/rust-architecture-decisions.md)). |
