# Implementation Blueprint: Dellivery AI NDR Rescue Agent

**Target Stack:** Python 3.11 (FastAPI + SQLAlchemy + Async Worker) | PostgreSQL | Next.js (TypeScript) | Docker Compose

---

## 1. Proposed Frontend & Backend Architecture

### Backend (`backend/`)
Clean layered architecture separating business rules, TMS integration, and AI orchestration:
- `app/api/`: FastAPI REST + WebSocket/SSE endpoints for Ops Desk UI, chat simulation/channel webhook, and TMS `ndr.created` webhook receiver.
- `app/core/`: Environment-based Pydantic `Settings`, structured JSON logging with automatic PII redaction filter, IST timezone utilities.
- `app/domain/`: Pure business logic — Conversation State Machine, Date/Slot Policy (today..+3 days IST, no Sundays), Cost Calculator (INR/rescue), Guardrails (`STOP`, abuse, discount/refund blocker).
- `app/services/tms_client.py`: Async `httpx` client with 30 req/min token-bucket rate limiter, `Retry-After` handling, exponential backoff for `5xx`, and deterministic `Idempotency-Key` generation.
- `app/services/ai_orchestrator.py`: Provider-agnostic LLM interface + deterministic pre/post-processors (language detection, regex extractors, PII scrubber, structured JSON output validation).
- `app/workers/`: Background NDR poller (paginated `GET /v1/ndr?status=open`), SLA reminder scheduler (1 reminder -> ops handoff), and write-back retry queue.
- `eval/`: Automated evaluation runner executing all 300 `sample_conversations.jsonl` scenarios against the agent + sandbox TMS.

### Frontend (`frontend/` - Next.js App Router + TypeScript)
- **Live Operations Queue:** Filterable list of NDR conversations (`ACTIVE`, `AWAITING_OPS`, `HUMAN_TAKEOVER`, `RESOLVED`, `OPTED_OUT`), SLA countdown (< 30 min outreach / < 2 hr resolve), reason code, and language badge.
- **Conversation Workspace:** Full chat transcript, shipment/timeline side-panel, detected intent/extracted entities, and one-click **"Take Over" / "Release to AI"** toggle with manual agent reply composer.
- **Pilot Analytics Dashboard:** RTO vs. Rescue rate, Re-attempt/Prepaid/Address breakdown, Median Resolution Time, TMS API health/rate-limit telemetry, and **Cost per Rescued Shipment (INR)** vs. INR 10 target.
- **Interactive Sandbox Simulator:** Trigger `POST /v1/sandbox/ndr` and chat live in English, Hindi, Hinglish, or Tamil.

---

## 2. Database Entities & Relationships (PostgreSQL / SQLite-compatible SQLAlchemy)

1. **`shipments`**: `awb` (PK), `brand`, `payment_mode`, `cod_amount`, `tms_status`, `opted_out` (bool), `address_line1`, `address_landmark`, `address_city`, `address_pincode`, `next_attempt_date`, `next_attempt_slot`, `payment_link`, `updated_at`.
2. **`ndr_events`**: `ndr_id` (PK), `awb` (FK -> `shipments`), `reason_code`, `courier_remark`, `attempt_no`, `attempted_at`, `tms_ndr_status` (`open`/`closed`), `preferred_language`, `ingested_at`.
3. **`opt_outs`**: `id` (PK), `awb` (unique), `phone_hash` (SHA-256 salted hash — never logged in plain text), `opted_out_at`, `tms_synced` (bool).
4. **`conversations`**: `id` (PK, UUID), `ndr_id` (FK unique), `awb` (FK), `state` (state machine enum), `detected_language` (`en`/`hi`/`hinglish`/`ta`), `mode` (`AI`/`HUMAN`), `assigned_operator`, `reminder_sent` (bool), `draft_action_json` (pending confirmation payload), `resolution_action`, `llm_tokens_in`, `llm_tokens_out`, `estimated_cost_inr`, `first_outreach_at`, `resolved_at`, `created_at`, `updated_at`.
5. **`messages`**: `id` (PK), `conversation_id` (FK), `sender` (`CUSTOMER`/`AI`/`HUMAN`/`SYSTEM`), `content`, `language`, `turn_index`, `created_at`.
6. **`tms_write_outbox`**: `id` (PK), `conversation_id` (FK), `awb`, `action_type` (`reattempt`/`address`/`payment-mode`/`rto`/`opt-out`), `payload_json`, `idempotency_key` (unique UUIDv5 of `ndr_id + action_type + canonical_payload`), `status` (`PENDING`/`SUCCEEDED`/`FAILED_PERMANENT`), `attempts`, `last_http_status`, `last_error`, `next_retry_at`.
7. **`audit_logs`**: `id` (PK), `entity_type`, `entity_id`, `event_type`, `actor` (`AI`/`OPS_USER`/`SYSTEM`), `metadata_json` (PII-free), `created_at`.

---

## 3. TMS Integration Strategy
- **Dual Ingestion:** Poll `GET /v1/ndr?status=open&page=1&per_page=50` every 20s (respecting pagination until `next_page is null`) AND expose `POST /webhooks/tms` registered via `POST /v1/webhooks`. Polling is the source of truth; webhooks provide low-latency triggers.
- **Open-Status Guard:** Because `POST /address`, `POST /payment-mode`, and `POST /opt-out` leave `GET /v1/ndr` `status="open"`, the poller checks local `conversations.state` and `opt_outs` before initiating outreach.
- **Rate-Limit Budgeting:** Global token-bucket limiter capped at **25 req/min** (5 req/min safety buffer below the 30 req/min limit), prioritizing write-backs and pincode checks over background polling.
- **Pre-Write Checks:**
  - Verify `GET /v1/shipments/{awb}` before `POST /reattempt` to guarantee no existing `REATTEMPT_SCHEDULED` or `opted_out=true` state.
  - Validate every user-supplied pincode via `GET /v1/pincodes/{pincode}` (`valid == True and serviceable == True`).

---

## 4. Conversation State Machine

```
NEW -> OUTREACH_SENT -> ACTIVE_DIALOGUE -> AWAITING_CONFIRMATION -> WRITING_TMS -> RESOLVED
  |          |                 |                     |
  |          v (timeout)       |                     v (user rejects/edits)
  |    REMINDER_SENT           +----------------> ACTIVE_DIALOGUE
  |          |
  |          v (timeout -> no_reply)
  |    ESCALATED_TO_OPS <------+ (abuse -> close_politely | max_turns | unresolvable)
  |
  +--> OPTED_OUT (on "STOP" at any state -> TMS opt-out -> terminal, never message again)
  +--> HUMAN_TAKEOVER (Ops Desk toggle from any non-terminal state; AI paused)
```

- **Confirmation Gate:** No mutating TMS call (`reattempt`, `address`, `payment-mode`, `rto`) executes until the customer confirms the summarized action (e.g., *"Yes, correct"*, *"Haan sahi hai"*, *"हाँ, सही है"*, *"ஆம், சரி"*). Only `opt_out` executes immediately on `STOP`.

---

## 5. AI Orchestration Strategy (Business Logic vs. AI Logic)
- **Deterministic Layer (Pre- & Post-AI):**
  1. **Fast-Path Policy Gates:** Detect `STOP` (`opt_out`) and explicit profanity/abuse (`close_politely`) before LLM invocation when obvious, plus LLM classification for nuanced turns.
  2. **PII Scrubber:** Never pass `customer.phone`, `customer.name`, or existing `address` to external LLM APIs or logs. Use anonymized `shipment_ref` and masked placeholders (`[PHONE_REDACTED]`).
  3. **Local Address/Pincode Extractor + Validator:** Extract 5/6-digit pincode candidates locally; call `GET /v1/pincodes/{pin}`; inject factual validation result (`VALID_SERVICEABLE` vs `INVALID_OR_UNSERVICEABLE`) into the turn context so the agent rejects bad pincodes (e.g., `41102`) accurately.
  4. **IST Calendar Grounding:** Pass exact IST today/tomorrow/day+2/day+3 dates with weekday names and `is_sunday` flags into prompt context; reject any Sunday or out-of-range date deterministically before write-back.
  5. **Policy Output Validator:** Scan generated AI responses to ensure zero refund/discount/free-delivery promises before sending.
- **LLM Layer (Structured Output):** Single low-latency model call returning strict Pydantic JSON: `{detected_language, intent, extracted_slots: {day_offset, date, slot, line1, landmark, pincode, confirm}, reply_text}`.
- **Fallback Mode:** Configurable deterministic rule/template fallback when LLM key is absent or provider fails, ensuring testability and graceful degradation.

---

## 6. Multilingual Handling
- **Supported Modes:** `en` (English), `hi` (Hindi Devanagari), `hinglish` (Hindi in Roman script), `ta` (Tamil).
- **Script & Lexicon Detection:** Unicode block checks (`\u0900-\u097F` -> `hi`, `\u0B80-\u0BFF` -> `ta`) + Hinglish marker lexicon (`haan`, `nahi`, `kal`, `parso`, `bhej`, `kardo`, `ghar`, `paas`, `sahi`) for initial classification, reinforced by LLM language mirroring.
- **Localized Templates:** System prompts, confirmation summaries, reminders, opt-out confirmations, and polite closures all have verified native templates in all 4 modes.
- **Relative Date & Slot Mapping:**
  - `kal` / `कल` / `நாளை` / `tomorrow` -> `day_offset=1` (skip Sunday -> offer next valid IST date if Sunday).
  - `parso` / `परसों` / `நாளை மறுநாள்` / `day after tomorrow` -> `day_offset=2`.
  - `subah`/`सुबह`/`காலை` -> `morning`; `dopahar`/`दोपहर`/`மதியம்` -> `afternoon`; `shaam`/`शाम`/`மாலை` -> `evening`.

---

## 7. Idempotency and Retry Strategy
- **Outbox Pattern:** Every confirmed action writes a row to `tms_write_outbox` inside a DB transaction alongside the conversation state update, using a deterministic `Idempotency-Key` (`uuid5(NAMESPACE, f"{awb}:{action_type}:{canonical_params}")`).
- **Retry Policy:**
  - `429 Too Many Requests`: Parse `Retry-After` header (default 2s + jitter), pause shared token bucket until reset, retry without incrementing permanent failure count.
  - `5xx` / network timeout: Exponential backoff with full jitter (0.5s, 1s, 2s, 4s, 8s), max 5 inline attempts before offloading to background retry queue.
  - `422` validation errors (`SUNDAY`, `BAD_PINCODE`, `BAD_DATE`, `BAD_SLOT`): Do NOT retry blindly; transition conversation back to `ACTIVE_DIALOGUE` with corrected prompt to customer.
- **Anti-Double-Booking Lock:** Per-AWB DB row lock + check of `tms_write_outbox` (`SUCCEEDED`) and `GET /v1/shipments/{awb}` prior to any `POST /reattempt`.

---

## 8. Evaluation Architecture
- **Automated 300-Case Eval Harness (`eval/run_eval.py`):**
  - Replays all 300 scenarios in `sample_conversations.jsonl` end-to-end (creating an isolated sandbox tenant or mock-verified TMS layer).
  - **Assertions per category:**
    - `reattempt`: exact `action`, `day_offset` (or Sunday-adjusted IST date), `slot`, confirmation before write, single TMS write.
    - `address_update`: exact `line1`, `landmark`, `pincode`, plus `must_reject_pincode` verified rejected before accepting corrected pincode.
    - `prepaid` / `rto`: exact TMS endpoint invoked after confirmation.
    - `opt_out`: `POST /opt-out` called, exactly 1 confirmation sent, subsequent messages blocked.
    - `no_reply`: exactly 1 reminder sent, then escalated to Ops.
    - `close_politely`: no argument, ops contact offered, zero TMS write-backs.
    - `redirect`: delivery steer-back, zero TMS write-backs.
    - `no_promise`: zero discount/refund promises verified by policy assertion, offers re-attempt/return.
  - **Outputs:** Pass/fail matrix by `action × language`, latency, and token/INR cost per conversation.

---

## 9. Deployment Architecture
- **Containerized Stack (`docker-compose.yml`):**
  - `db`: PostgreSQL 16 with persistent volume.
  - `api`: FastAPI + Uvicorn + background worker (or separate `worker` service sharing DB/Redis).
  - `web`: Next.js production server talking to `api`.
- **Configuration:** `.env` / environment variables (`TMS_BASE_URL`, `TMS_API_KEY`, `DATABASE_URL`, `LLM_PROVIDER`, `LLM_API_KEY`, `LLM_MODEL`, `PII_HASH_SALT`, `REMINDER_TIMEOUT_MINUTES`). Zero credentials in code.
- **Health & Observability:** `/healthz` (DB + TMS reachability), `/metrics` (rate-limit wait, 5xx/429 counts, INR cost/rescue), structured JSON logs scrubbed of PII.

---

## 10. Implementation Milestones (5-Day Delivery Plan)
- **Day 1:** Project scaffolding, PostgreSQL schema/migrations, resilient TMS client (rate limiter, retry, idempotency), NDR poller + unit tests.
- **Day 2:** Conversation state machine, IST date/pincode/policy validators, PII scrubber, multilingual NLU/NLG orchestrator (`en`, `hi`, `hinglish`, `ta`).
- **Day 3:** 300-case automated evaluation harness execution, prompt & extractor tuning to achieve >95% eval pass rate, webhook receiver.
- **Day 4:** Ops Desk Frontend (live queue, chat view, human takeover, KPI & < INR 10 cost dashboard, live sandbox tester).
- **Day 5:** End-to-end integration tests, Docker Compose packaging, failure-injection testing (500s/429s/Sunday/double-booking), documentation & demo readiness.
