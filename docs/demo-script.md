# 5-Minute FDE Demonstration Script — Dellivery NDR Rescue Agent

**Target Audience:** Ritu Malhotra (Head of Last-Mile Ops), Fatima (NDR Desk Lead), Karan (TMS Engineering)  
**Pre-flight Setup:**
```powershell
# Terminal 1 (Optional — Hybrid Rust TMS Gateway mode):
cd tms-gateway
$env:GATEWAY_SHARED_SECRET="demo-gateway-shared-secret-1234"
$env:TMS_BASE_URL="https://d2fx6o52qv8n2b.cloudfront.net"
.\target\release\tms-gateway.exe

# Terminal 2: Start Backend (with .env containing a fresh TMS_API_KEY; set TMS_GATEWAY_MODE=rust for hybrid routing)
cd ..\backend
.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\uvicorn.exe app.main:app --host 0.0.0.0 --port 8000

# Terminal 3: Start Frontend
cd ..\frontend
npm run start
```
Verify readiness: `curl http://localhost:8000/readyz` -> `{"status":"ready","database":"ok","tms_gateway_mode":"..."}`.

---

## 0:00–0:30 — Business Problem & Architecture
- **Narrative:** Explain the baseline challenge—18% first-attempt COD failure, 35% manual reach rate, and 31% pilot RTO costing INR 150–200 per RTO.
- **Show:** Architecture overview in [README.md](../README.md) — highlight strict separation between deterministic logistics policy (IST rules, pincode validation, `STOP`, outbox idempotency) and AI NLU.

## 0:30–1:15 — Live NDR Shipment Queue & Dashboard
- **Open:** `http://localhost:3000/` (Operations Overview) and `http://localhost:3000/shipments` (Live NDR Queue).
- **Point Out:**
  - Real DB-backed KPIs separating **Measured** counts from **Estimated** RTO savings (`₹175/RTO`) and AI cost/rescue (`< ₹10` target).
  - Queue filters (`NDR Reason`, `Conversation State`, `Brand`, `Language`, `Ownership`) and masked customer identifiers (`******1521`) — zero raw phone numbers exposed.

## 1:15–2:30 — Multilingual Customer Conversation (Live Sandbox)
- **Seed a fresh sandbox NDR** (or pick an open AWB in `/chat`):
  ```powershell
  curl -X POST https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/ndr `
    -H "Authorization: Bearer $env:TMS_API_KEY" `
    -H "Content-Type: application/json" `
    -d '{"reason_code":"CUSTOMER_NOT_REACHABLE","language":"hinglish","customer_name":"Demo User"}'
  ```
- **Open:** `http://localhost:3000/chat`, select the AWB (or enter it).
- **Run Conversation:**
  1. Customer sends: `Main ghar pe nahi tha, parso subah theek hai`
  2. **Observable:** Agent dynamically mirrors Hinglish (`detected_language: hinglish`), validates IST date (`today + 2`, non-Sunday), and asks for explicit confirmation without mutating TMS yet.
  3. Also demonstrate safety guardrails if time permits: `"Discount do toh le lunga"` -> agent refuses discount/refund promise and offers reattempt or return.

## 2:30–3:15 — Confirmed TMS Write-Back Verification
- **Customer sends confirmation:** `Haan sahi hai`
- **Observable:**
  - Agent replies that re-attempt is scheduled in the system.
  - Verify directly against live TMS API:
    ```powershell
    curl -H "Authorization: Bearer $env:TMS_API_KEY" https://d2fx6o52qv8n2b.cloudfront.net/v1/shipments/<AWB>
    ```
  - Output confirms `"status": "REATTEMPT_SCHEDULED"` and a single `"REATTEMPT_SCHEDULED"` timeline event.

## 3:15–4:00 — Human Takeover & Complete Shipment Timeline
- **Open:** `/conversations` -> click an active thread (or start a `COD_NOT_READY` chat).
- **Click `Take Over Conversation`** (with operator `fatima@dellivery.in`):
  - **Observable:** `SYSTEM` banner appears; sending a customer message from `/chat` saves the customer turn while AI produces **zero** automated replies.
  - Operator sends a manual reply in Ops Console -> appears immediately in both Ops Console and `/chat`.
  - Click `Release Back to AI` -> AI resumes handling subsequent customer turns.
- **Open `/shipments/<AWB>`:** Show the full chronological timeline (`NDR_CREATED` -> `NDR_DETECTED` -> `CONVERSATION_STARTED` -> messages -> `CUSTOMER_CONFIRMED_ACTION` -> `TMS_ACTION_SUBMITTED` -> `TMS_WRITE_SUCCEEDED_REATTEMPT`).

## 4:00–5:00 — Idempotency, Failure Recovery, Safety & Business Impact
- **Show:** `TMS Write Outbox` card on `/shipments/<AWB>` displaying the deterministic `Idempotency-Key` and attempt count.
- **Summarize Safety & Resilience:**
  - `25 req/min` shared priority token bucket (`429 Retry-After` + `5xx` backoff).
  - Timeout reconciliation via `GET /v1/shipments/{awb}` + crash recovery on startup (`reconcile_pending_outbox`).
  - `STOP` immediate opt-out (`POST /opt-out` + permanent local suppression even when TMS keeps open-NDR status).
  - 300-case automated evaluation benchmark: **300/300 (100%)** using deterministic fallback NLU (`LLM_PROVIDER=fallback`) and local simulated TMS transport.
