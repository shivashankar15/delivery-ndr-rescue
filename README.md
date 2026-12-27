# Dellivery NDR Rescue Agent

Production-minded AI-powered Non-Delivery Report (NDR) Rescue Agent and Operations Command Center built for Dellivery's last-mile D2C logistics operations.

---

## 1. Project Overview
Dellivery NDR Rescue automates multilingual customer outreach on chat within minutes of a failed Cash-on-Delivery (COD) attempt, resolves fixable delivery failures through deterministic policy validation and idempotent Transport Management System (TMS) write-backs, and gives the Gurugram operations desk a unified command center with real-time human takeover.

> **Status Note:** This is a completed engineering challenge prototype verified against the Dellivery TMS sandbox and local evaluation harness. It has **not** been deployed to production or run in a live 4-week merchant pilot.

### Documentation Index
- [Discovery Report](docs/discovery.md) · [Implementation Plan](docs/implementation-plan.md) · [Architecture](docs/architecture.md)
- [API Contracts](docs/api-contracts.md) · [Operations Console Guide](docs/ops-console.md)
- [Final Audit Report](docs/final-audit-report.md) · [300-Case Evaluation Report](docs/evaluation-report.md) · [Requirement Traceability](docs/requirement-traceability.md)
- [5-Minute Demo Script](docs/demo-script.md) · [FDE Technical Walkthrough](docs/fde-walkthrough.md)

## 2. Business Problem
- **~18%** of COD shipments fail on the first delivery attempt, generating an NDR event.
- Dellivery's 40-person NDR desk manually calls from spreadsheets, reaching only **~35%** of customers—often after couriers already trigger Return-to-Origin (RTO).
- Baseline pilot RTO stands at **31%**, costing brands **INR 150–200** in two-way freight per RTO and driving brand churn.
- **4-Week Pilot Targets:** Cut RTO from **31% to < 24%**, achieve **> 70%** re-attempt success, reach customers within **30 minutes**, keep median resolution **< 2 hours**, and keep AI + messaging cost **< INR 10 per rescued shipment**.

## 3. Proposed Solution
An autonomous, policy-guarded conversational rescue engine coupled with a live Operations Command Center:
- Continuously ingests open NDRs via rate-limited paginated polling (with webhook support extensible).
- Engages customers across **English, Hindi, Hinglish, and Tamil** (including Roman Tamil and code-switching).
- Enforces strict IST delivery calendar rules, pincode validation, explicit customer confirmation, and idempotent TMS write-backs.
- Protects customer privacy (PII scrubbing + masked UI identifiers) and enforces immediate `STOP` suppression and non-argumentative abuse/discount handling.

## 4. System Architecture

```mermaid
flowchart LR
    TMS["Dellivery TMS API<br/>(30 req/min, 5xx/429, Idempotency-Key)"]
    Poller["NdrPoller & Ingestion<br/>(25 rpm Token Bucket, LOW priority)"]
    Reminder["One-Time Reminder Worker<br/>(1 reminder -> HUMAN_HANDOFF)"]
    Orchestrator["Conversation Orchestrator<br/>(12-State Machine + Policy Engine)"]
    Outbox["Idempotent Write Outbox<br/>(Per-AWB Lock + GET Reconciliation)"]
    NLU["AI Provider Abstraction<br/>(Gemini Structured JSON / Deterministic Fallback)"]
    DB[("PostgreSQL / SQLite<br/>8 Core Tables")]
    OpsAPI["FastAPI REST APIs<br/>(/api/ops/*, /api/eval/*, /healthz, /readyz)"]
    UI["Next.js Operations Console<br/>(Dashboard, Queue, Timeline, Takeover, Web Chat)"]

    TMS <-->|"Paginated GET /v1/ndr"| Poller
    Poller --> DB
    Reminder <--> DB
    UI <--> OpsAPI
    OpsAPI <--> Orchestrator
    Orchestrator <-->|"PII-scrubbed context"| NLU
    Orchestrator <--> Outbox
    Outbox <-->|"Idempotent POST + GET Reconcile"| TMS
    Orchestrator <--> DB
```

### Conversation State Machine
```mermaid
stateDiagram-v2
    [*] --> INITIATED
    INITIATED --> AWAITING_CUSTOMER: Initial outreach sent
    AWAITING_CUSTOMER --> COLLECTING_SLOT: Reattempt intent (partial date/slot or rejected Sunday)
    AWAITING_CUSTOMER --> COLLECTING_ADDRESS: Address intent (missing line1 or bad pincode)
    COLLECTING_ADDRESS --> COLLECTING_LANDMARK: Valid line1 & pincode, missing landmark
    COLLECTING_LANDMARK --> AWAITING_FINAL_CONFIRMATION: Landmark provided
    AWAITING_CUSTOMER --> COLLECTING_PAYMENT_CONFIRMATION: Prepaid intent
    COLLECTING_SLOT --> AWAITING_FINAL_CONFIRMATION: Valid IST date & slot collected
    COLLECTING_PAYMENT_CONFIRMATION --> ACTION_PENDING: Customer confirms
    AWAITING_FINAL_CONFIRMATION --> ACTION_PENDING: Customer confirms
    ACTION_PENDING --> RESOLVED: Outbox TMS write SUCCEEDED
    ACTION_PENDING --> HUMAN_HANDOFF: Ambiguous TMS failure / review needed
    AWAITING_CUSTOMER --> HUMAN_HANDOFF: Unanswered after 1 reminder / repeated unclear
    AWAITING_CUSTOMER --> CLOSED: Abusive customer (polite closure, 0 TMS writes)
    AWAITING_CUSTOMER --> OPTED_OUT: STOP detected (TMS opt-out synced)
```

## 5. Technology Stack
- **Backend:** Python 3.11, FastAPI, SQLAlchemy 2.x (async), Alembic, HTTPX, Pydantic v2, Uvicorn.
- **Database:** PostgreSQL 16 (production / Docker Compose) with `asyncpg` & `psycopg`, plus `aiosqlite` for fast local unit testing.
- **AI / NLU:** `google-genai` (Gemini structured JSON output) behind `BaseNluProvider` with deterministic safety/policy pre-checks and `DeterministicNluProvider` fallback.
- **Frontend:** Next.js 15 (App Router), TypeScript, Tailwind CSS, TanStack React Query, Lucide icons.
- **Infrastructure:** Docker, Docker Compose, environment-based configuration (`pydantic-settings`).

## 6. Main Capabilities
- Rate-limited (25 req/min target with priority queueing) TMS ingestion and write-back.
- All 5 NDR failure resolution workflows with explicit confirmation before mutation.
- Dynamic multilingual detection & mirroring (`en`, `hi`, `hinglish`, `ta`).
- Persistent one-time reminder & no-reply escalation worker surviving restarts.
- Operations Command Center with live KPIs, 11-column filterable queue, chronological timeline, brand configuration, human takeover/release, and WhatsApp-style customer web chat.

## 7. Five NDR Resolution Flows
1. **`CUSTOMER_NOT_REACHABLE`:** Explains missed attempt, collects valid IST date (`today..+3 days`, excluding Sunday) and slot (`morning`/`afternoon`/`evening`), obtains confirmation, books `POST /reattempt`.
2. **`ADDRESS_ISSUE`:** Collects house/flat number (`line1`), `landmark`, and 6-digit `pincode` locally; checks `GET /pincodes/{pin}` to reject invalid 5-digit and valid-but-unserviceable pincodes; obtains confirmation, writes `POST /address`.
3. **`FUTURE_DELIVERY_REQUESTED`:** Validates preferred IST date/slot (rejecting Sundays and >3-day dates), confirms, books `POST /reattempt`.
4. **`CUSTOMER_REFUSED`:** Handles *"never ordered"* and explicit refusal non-argumentatively; confirms cancellation before calling `POST /rto`.
5. **`COD_NOT_READY`:** Offers re-attempt or online prepaid switch (`POST /payment-mode`), clarifies payment must be completed at the returned TMS `payment_link`, confirms, and returns the link.

## 8. Multilingual Support
- Supports **English (`en`)**, **Hindi Devanagari (`hi`)**, **Hinglish (`hinglish`)**, and **Tamil (`ta`, including Roman Tamil)** with dynamic per-turn detection (`agents/language.py`).
- Preserves customer language across turns even when `customer.preferred_language` is `null` (30.7% of seeded NDR events).

## 9. TMS Integration
- Built in `backend/app/integrations/tms_client.py` against `https://d2fx6o52qv8n2b.cloudfront.net/`:
  - Bearer authentication, paginated `GET /v1/ndr?status=open`, `GET /v1/shipments/{awb}`, `GET /v1/pincodes/{pincode}`, and all 5 write endpoints.
  - Shared `PriorityRateLimiter` (25 req/min, reserving slots for live actions over background polling).
  - Global `429 Retry-After` cooldown propagation and jittered exponential backoff for `5xx` reads.

## 10. Idempotency and Failure Recovery
- `OutboxService` (`backend/app/services/outbox_service.py`) persists every intended write in `tms_write_outbox` before sending, using a deterministic `operation_identity` and UUIDv5 `Idempotency-Key`.
- Enforces per-AWB locking (`asyncio.Lock` + PostgreSQL `SELECT ... FOR UPDATE`), database uniqueness constraints, and pre-write `GET /v1/shipments/{awb}` checks to prevent duplicate re-attempts.
- On write timeout or ambiguous `5xx`, reconciles via `GET /v1/shipments/{awb}`: marks `SUCCEEDED` if landed, retries at most once with the **exact same `Idempotency-Key`** if untouched (`NDR`), or flags `HUMAN_HANDOFF` (`NEEDS_HUMAN_REVIEW`). Startup recovery (`reconcile_pending_outbox()`) heals `PENDING`/`IN_FLIGHT` rows after restarts.

## 11. Database Schema Overview
8 tables managed via Alembic migrations `0001`–`0003`:
- `shipments` (AWB PK, masked phone + SHA-256 phone hash, address, payment/attempt projection, `opted_out`)
- `ndr_events` (`ndr_id` PK, `awb` FK, reason, attempt, `tms_ndr_status`)
- `opt_outs` (`awb` unique, salted `phone_hash`, `tms_synced`)
- `conversations` (UUID PK, 12-state `CheckConstraint`, `human_takeover`, `takeover_at`, `released_at`, `reminder_sent`, `draft_action_json`, token/INR cost fields)
- `messages` (`conversation_id` FK, `sender` `CUSTOMER|AI|HUMAN|SYSTEM`, `turn_index`)
- `tms_write_outbox` (unique `operation_identity` & `idempotency_key`, `status`, `attempts`, `response_json`)
- `audit_logs` (PII-scrubbed chronological system/operator/TMS audit records)
- `brand_configs` (per-brand tone, languages, allowed actions, reminder overrides)

## 12. Evaluation Endpoints
Conditionally enabled when `EVAL_ENDPOINTS_ENABLED=true` (disabled `404` in production):
- `POST /api/eval/conversations` — `{"awb", "tms_api_key"}` -> `{"conversation_id", "messages": [{"text"}]}`
- `POST /api/eval/conversations/{id}/messages` — `{"text"}` -> `{"messages": [{"text"}]}`

## 13. Operations Dashboard
- `GET /api/ops/metrics`, `/shipments`, `/shipments/{awb}`, `/shipments/{awb}/timeline`, `/conversations`, `/conversations/{id}`, `/brands`, `PUT /brands/{brand_name}`, and `/api/ops/chat/*`.
- Next.js Console (`/`, `/shipments`, `/shipments/[awb]`, `/conversations`, `/conversations/[id]`, `/brands`, `/chat`) uses real backend APIs with masked PII (`******1521`) and explicitly distinguishes measured KPIs from estimated RTO savings.

## 14. Human Takeover
- `POST /api/ops/conversations/{id}/takeover` pauses AI auto-replies in `ConversationOrchestrator`, records `assigned_operator` + `takeover_at`, and appends a `SYSTEM` event.
- Incoming customer messages remain stored while AI stays silent; operator messages (`POST .../messages`) appear in the same timeline; `POST .../release` records `released_at` and restores AI state.

## 15. Security and Privacy
- `PiiRedactingFormatter` scrubs 10-digit phones, addresses, `tms_api_key`, `gemini_api_key`, and `authorization` from all structured JSON logs.
- External Gemini prompts scrub phone numbers and omit customer names/addresses.
- `OPS_API_KEY` protects `/api/ops/*` when set; `Settings.validate_production_safety()` blocks unsafe production startups (`EVAL_ENDPOINTS_ENABLED=true`, empty `OPS_API_KEY`, default `PII_HASH_SALT`, or `*` CORS).

## 16. Local Installation
```powershell
# Backend
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# Frontend
cd ..\frontend
npm install
```

## 17. Environment Configuration
```powershell
Copy-Item .env.example .env
python scripts/create_sandbox_tenant.py --name dellivery-pilot
```
Configure in `.env`: `DATABASE_URL`, `TMS_API_KEY`, `EVAL_ENDPOINTS_ENABLED`, `LLM_PROVIDER` (`gemini` or `fallback`), `GEMINI_API_KEY`, `OPS_API_KEY`, `PII_HASH_SALT`, `CORS_ORIGINS`.

## 18. Database Migrations
```powershell
cd backend
.\.venv\Scripts\alembic.exe upgrade head
```

## 19. Running Backend
```powershell
cd backend
.\.venv\Scripts\uvicorn.exe app.main:app --host 0.0.0.0 --port 8000
```
Health & readiness: `GET /healthz`, `GET /readyz`.

## 20. Running Frontend
```powershell
cd frontend
npm run build
npm run start
```
Open `http://localhost:3000/` (Ops Console) and `http://localhost:3000/chat` (Customer Web Chat).

## 21. Running Tests
```powershell
cd backend
# Unit, contract, and failure-injection suite (32 tests, mocked TMS)
.\.venv\Scripts\pytest.exe -m "not integration" -v

# Live TMS sandbox integration test (1 test against live sandbox)
$env:RUN_SANDBOX_TESTS="1"; .\.venv\Scripts\pytest.exe -m integration -v
```

## 22. Running the 300-Case Evaluation
```powershell
cd backend
$env:LLM_PROVIDER="fallback"
.\.venv\Scripts\python.exe -m app.evaluation.runner --dataset <path-to-sample_conversations.jsonl> --report eval_report.json
```
Measured **300/300 (100.0%)** using `DeterministicNluProvider` (`LLM_PROVIDER=fallback`) against the local simulated TMS transport (`InMemorySandboxTmsTransport`). This measures deterministic policy, state machine, language routing, and write-back orchestration—it does **not** represent live Gemini LLM accuracy or latency.

## 23. Docker Deployment
```powershell
docker compose up --build
```
Starts PostgreSQL 16 (`db`), FastAPI (`backend` running `alembic upgrade head` on startup), and Next.js (`frontend`).

## 24. Known Limitations & Test Scope
- **Tested & Verified:**
  - **32/32** backend unit, eval-contract, and failure-injection tests (`pytest -m "not integration"`, SQLite async + mocked TMS).
  - **1/1** live Dellivery TMS sandbox integration test (`pytest -m integration`, 33 total automated tests).
  - **300/300** gold conversation benchmark in **fallback NLU mode (`LLM_PROVIDER=fallback`) with local simulated TMS (`InMemorySandboxTmsTransport`)** — not live Gemini performance.
  - Alembic migrations `0001`–`0003` on SQLite async, Next.js production build (`npm run build`), and live FastAPI + Next.js + TMS sandbox E2E UI capture.
- **Not Yet Executed Live (Blocked by Host Environment):**
  - **PostgreSQL / Docker Compose Live Execution:** Docker Desktop daemon was not running on the verification host, so live PostgreSQL migrations and `SELECT ... FOR UPDATE` row locking were not executed against a live Postgres server.
  - **Live Gemini API Benchmark:** `GEMINI_API_KEY` was not configured; Gemini structured JSON parsing and PII scrubbing were verified with mocked provider responses, while live Gemini accuracy, latency, and token cost remain unmeasured.
  - **Production Deployment & Pilot Metrics:** Not yet deployed to production; business pilot outcomes (`RTO < 24%`, `> 70%` reattempt success, `< INR 10/rescue`) are design targets, not measured live pilot results.
  - **Horizontal Multi-Worker Locking:** `_CONV_LOCKS` and `eval_tms_keys` are in-process; multi-replica production deployments should run single-worker per shard or move eval-key/turn locks to Redis.
