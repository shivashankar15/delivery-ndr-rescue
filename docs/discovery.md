# Engineering Discovery Report: Dellivery AI NDR Rescue Agent

**Prepared for:** Dellivery Operations & Engineering Leadership | **Date:** 2026-12-27 | **Phase:** Discovery & Reconnaissance (5-Day Pilot)

---

## 1. Users and Stakeholders
- **End Customers (COD Shoppers):** Recipients across 10+ Indian cities replying in English, Hindi (Devanagari), Hinglish (Roman), and Tamil; expect fast, low-friction chat resolution.
- **NDR Operations Desk (40 agents, Gurugram; Lead: Fatima):** Currently handles manual outbound calls; needs unified conversation visibility, escalation queues (no-reply, abusive, complex), and instant human takeover.
- **Head of Last-Mile Operations (Ritu Malhotra):** Owns RTO reduction, SLA adherence, brand retention, policy compliance (no unauthorized discounts/refunds), and unit economics (< INR 10/rescue).
- **TMS Engineering Team (Karan):** Owns the legacy Transport Management System API; requires strict rate-limit compliance (30 req/min), retry safety, and idempotent writes to prevent courier double-booking.
- **Legal & Compliance:** Prohibits sending customer phone numbers/addresses to third-party AI logs and mandates immediate, permanent suppression on `STOP`.
- **D2C Brand Clients (10 pilot brands in dataset; 2,000 total):** Sensitive to INR 150–200 two-way freight loss per RTO and unauthorized promises.

## 2. Current Operational Workflow
1. ~18% of COD shipments fail on first delivery attempt, generating an NDR event in the TMS.
2. Gurugram NDR desk exports/reads shipments into spreadsheets and places manual phone calls.
3. Only ~35% of customers are reached, often after the courier has already initiated Return-to-Origin (RTO).
4. Baseline pilot RTO rate stands at **31%**, driving high freight losses and brand churn.

## 3. Major NDR Failure Categories (2,000-Record Dataset Analysis)
Inspection of `ndr_events.jsonl` (100% `COD`, `attempt_no` 1: 49.25%, `attempt_no` 2: 50.75%, COD INR 199–1,649) shows five reason codes across eight courier remarks:
1. **`CUSTOMER_NOT_REACHABLE` (757 / 37.9%):** *"Phone switched off, no answer at door"*.
2. **`ADDRESS_ISSUE` (462 / 23.1%):** *"Pincode mismatch"* (176), *"Address incomplete, house number missing"* (151), *"Could not locate, landmark needed"* (135).
3. **`FUTURE_DELIVERY_REQUESTED` (270 / 13.5%):** *"Customer asked to come later"*.
4. **`CUSTOMER_REFUSED` (266 / 13.3%):** *"Refused at door"* (136), *"Customer says not ordered"* (130).
5. **`COD_NOT_READY` (245 / 12.3%):** *"Customer did not have cash"*.

In the 300-conversation eval set (`sample_conversations.jsonl`), target outcomes span `reattempt` (97), `address_update` (55, incl. 11 invalid-pincode rejections), `prepaid` (31), `rto` (26), `no_reply` (21), `close_politely` (20 abusive), `redirect` (18 off-topic), `no_promise` (17 discount/refund demands), and `opt_out` (15 `STOP`).

## 4. Proposed Agent Workflow
1. **Ingest:** Poll `GET /v1/ndr?status=open` (every 15–30s, paginated `per_page=50`) + optional `POST /v1/webhooks` listener (`ndr.created` is unreliable alone). Deduplicate by `ndr_id` and suppress if `awb`/customer opted out.
2. **Initial Outreach (< 30 min SLA):** Send localized greeting + reason-specific prompt in `preferred_language` (or English/Hinglish fallback when `null`—30.7% of events).
3. **Multilingual Turn Loop:** Detect customer language/script (`en`, `hi`, `hinglish`, `ta`) dynamically; handle intent, guardrails (`STOP`, abuse, off-topic, discount demands), and slot/address validation (`GET /v1/pincodes/{pincode}` and IST Sunday/3-day window checks).
4. **Confirm & Write-Back:** Confirm structured resolution with customer, then execute idempotent TMS write (`reattempt`, `address`, `payment-mode`, `rto`, or `opt-out`).
5. **Reminder & Escalation:** Send exactly **1** reminder on silence, then assign to Ops Desk. Allow instant Ops takeover from UI at any turn.

## 5. Measurable Success Metrics (4-Week Pilot Targets)
- **RTO Rate:** Reduce from **31%** to **< 24%**.
- **Re-attempt Success Rate:** **> 70%**.
- **Median Resolution Time:** **< 2 hours** (with initial outreach **< 30 minutes**).
- **Eval Accuracy:** High pass rate across all 300 gold conversations (all 4 languages, 9 action types, 0 guardrail violations).
- **Unit Cost:** **< INR 10 per rescued shipment** (tracked via token + messaging cost telemetry).

## 6. Scope and Non-Scope
- **In Scope:** Automated TMS NDR ingestion, multilingual chat orchestration (`en`, `hi`, `hinglish`, `ta`), pincode/date/slot validation, idempotent TMS write-backs, Ops Desk console (live threads, takeover, analytics/cost tracking), automated 300-case eval harness.
- **Out of Scope:** Live WhatsApp/SMS telecom carrier billing contracts (use pluggable channel adapter + chat simulator), issuing refunds/discounts/free delivery, modifying TMS core courier routing, voice calling.

## 7. Technical Architecture
- **Backend (Python 3.11 + FastAPI + PostgreSQL + Redis/Worker):** Modular service with strict separation between deterministic workflow/policy engine, TMS client (token-bucket rate limiter, circuit/retry, idempotency), and AI NLU/NLG adapter.
- **Frontend (Next.js / React + TypeScript):** Ops Desk Console showing NDR queue, live chat timeline, human takeover toggle, escalation alerts, and KPI/cost-per-rescue dashboard.

## 8. Security and Privacy Risks
- **PII Leakage to Third-Party LLMs/Logs:** *Mitigation:* Scrub/redact phone numbers, names, and full addresses from all logs and external LLM prompts; parse addresses/pincodes locally via deterministic extractors or zero-retention pipelines; store PII encrypted/access-controlled in local DB only.
- **STOP Non-Compliance:** *Mitigation:* Deterministic pre-LLM keyword/regex check for `STOP`, immediate `POST /opt-out` call, and local suppression table checked before every outbound message.
- **Unauthorized Brand Promises:** *Mitigation:* Hard policy guardrails + output validator blocking discount/refund/free-shipping commitments.

## 9. Integration Risks (TMS Sandbox Findings)
Live API inspection revealed critical behaviours:
- **Rate Limit & Flakiness:** 30 req/min per key (`429` + `Retry-After`) and random `5xx` errors; naive polling/writes will stall or fail.
- **Double-Booking Risk:** `POST /reattempt` accepts overwriting calls if `Idempotency-Key` differs, appending duplicate courier events.
- **Open-NDR Drift:** `POST /address`, `POST /payment-mode`, and `POST /opt-out` leave `GET /v1/ndr` `status` as `"open"` (only `reattempt` and `rto` close it). Polling must track local resolution state to avoid re-messaging resolved/opted-out cases.
- **Validation Strictness:** Pincodes <6 digits return `200 {valid:false, serviceable:false}` on `GET /pincodes/{pin}` and `422 BAD_PINCODE` on `POST /address`; Sundays return `422 SUNDAY`; dates >3 days IST return `422 BAD_DATE`.

## 10. Implementation Priorities
1. **P0:** TMS resilient client (rate limiter, retries, idempotency) + DB schema + NDR poller/suppression.
2. **P0:** Deterministic state machine, date/pincode validators, and multilingual AI engine (`en`, `hi`, `hinglish`, `ta`) with PII redaction & guardrails.
3. **P0:** 300-conversation automated evaluation harness against TMS sandbox & gold actions.
4. **P1:** Ops Desk Console (conversations, human takeover, rescue & cost metrics).
5. **P2:** Webhook receiver (`POST /v1/webhooks`), deployment packaging (Docker Compose), and load/failure hardening.
