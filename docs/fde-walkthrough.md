# Forward Deployed Engineer (FDE) Technical Walkthrough

## Pilot Business Context & KPI Math
- **Baseline:** ~18% of COD shipments fail on first attempt; Gurugram desk (40 agents) reaches ~35% via phone; baseline RTO rate is **31%** at **INR 150–200** two-way freight cost per RTO.
- **4-Week Targets:**
  - **RTO Rate:** `31% -> < 24%` (>= 7 percentage-point drop).
  - **Re-attempt Success:** `> 70%`.
  - **Outreach & Resolution SLA:** First message `< 30 min`, median resolution `< 2 hours`.
  - **Unit Cost:** `< INR 10` per rescued shipment.
- **Formula Used in Code (`MetricsService`):**
  - `Rescued % = (unique AWBs with verified SUCCEEDED reattempt/address/prepaid) / (unique AWBs with >=1 outbound AI/HUMAN message) * 100`.
  - `Estimated RTO Savings = Rescued Shipments * ESTIMATED_RTO_COST_INR` (default `₹175`, explicitly labeled as an estimate).
  - `AI Cost / Rescue = Sum(estimated_cost_inr) / Rescued Shipments`.

---

## Architecture & Engineering Q&A

### 1. Why did you choose polling instead of webhooks?
During discovery, TMS engineering (Karan) confirmed the webhook feed (`POST /v1/webhooks`) drops `ndr.created` events. Implemented `NdrPoller` (`workers/ndr_poller.py`) uses paginated `GET /v1/ndr?status=open` as the reliable source of truth, persisting cursor progress (`self._next_page`) across failures and deduplicating on `ndr_id`. *Future enhancement:* add a `POST /webhooks/tms` low-latency trigger backed by the exact same `NdrIngestionService` deduplicator.

### 2. How do you handle TMS rate limits?
The TMS enforces 30 req/min per tenant key (`429` + `Retry-After`) plus random `5xx` errors. `PriorityRateLimiter` (`integrations/tms_client.py`) targets **25 req/min** (5 req/min safety margin) and reserves slots for `RequestPriority.HIGH` (live customer turns, pincode checks, TMS write-backs) so background polling (`LOW`) yields automatically. Any `429` triggers `notify_rate_limited(retry_after)` across all callers using that key, and `5xx` reads retry with jittered exponential backoff.

### 3. How do you prevent duplicate re-attempts?
Three layers prevent courier double-booking:
1. **Per-Conversation & Per-AWB Locking:** `_CONV_LOCKS` in `orchestrator.py` and `_AWB_LOCKS` + PostgreSQL `SELECT ... FOR UPDATE` in `outbox_service.py`.
2. **Deterministic Outbox Identity:** `tms_write_outbox` stores `operation_identity = f"{awb}:{ndr_id}:reattempt"` with a `UNIQUE` constraint and deterministic UUIDv5 `idempotency_key`. Retries reuse the identical key.
3. **Pre-Write Live TMS Check:** Before `POST /reattempt`, `OutboxService` calls `GET /v1/shipments/{awb}` and blocks/flags `NEEDS_HUMAN_REVIEW` (`HUMAN_HANDOFF`) if `REATTEMPT_SCHEDULED` already exists.

### 4. What happens when a write succeeds but its response is lost?
Write timeouts/transport drops raise `TmsAmbiguousWriteError` immediately without blindly retrying. `OutboxService._reconcile_ambiguous_write()` queries `GET /v1/shipments/{awb}`:
- If the shipment reflects the intended state (`REATTEMPT_SCHEDULED` with matching date/slot, updated address, `PREPAID_PENDING`, `RTO_CONFIRMED`, or `opted_out=true`), it marks the outbox `SUCCEEDED` and updates the conversation to `RESOLVED`.
- If TMS still shows untouched `NDR`, it retries at most once using the **exact same `Idempotency-Key`**.
- If still ambiguous or conflicting, it flags `NEEDS_HUMAN_REVIEW` and hands off to `HUMAN_HANDOFF`. Startup recovery (`reconcile_pending_outbox`) performs the same check after process crashes.

### 5. How do you detect customer language?
`detect_language()` (`agents/language.py`) inspects every incoming message dynamically using Unicode script ranges (`\u0900-\u097F` -> `hi`, `\u0B80-\u0BFF` -> `ta`), Roman Tamil lexicon (`naalai`, `kaalai`, `aam`, `sari`, `vendam`), and Hinglish markers (`kal`, `parso`, `haan`, `sahi`, `subah`, etc.), falling back to `conversation.detected_language` for ambiguous ASCII like `"STOP"`. This handles the 30.7% of NDR events with `preferred_language: null` and 29.3% Hinglish replies.

### 6. Why use deterministic policy alongside an LLM?
LLMs excel at natural paraphrasing and code-switching, but logistics compliance requires zero-hallucination guarantees. Therefore, `policy.py` and `orchestrator.py` own all state transitions, IST calendar rules (today..+3 days, no Sundays), pincode verification (`GET /v1/pincodes/{pin}`), `STOP`/abuse fast-paths, no-promise output validation (`reply_violates_no_promise_policy`), and confirmation gates. Even if Gemini returns malformed JSON or suggests an invalid date, deterministic policy blocks unauthorized TMS writes.

### 7. How do you prevent PII exposure?
- `PiiRedactingFormatter` (`core/logging.py`) scrubs 10-digit Indian phone numbers and sensitive dictionary keys (`phone`, `address`, `line1`, `landmark`, `tms_api_key`, `gemini_api_key`, `authorization`) from all logs.
- `GeminiNluProvider` strips phone numbers before calling Gemini and omits stored `customer_name` and street address fields from prompts.
- Ops UI APIs expose `customer_phone_masked` (`******1521`) and `opt_outs` stores salted SHA-256 `phone_hash` digests.

### 8. How does human takeover work?
`POST /api/ops/conversations/{id}/takeover` sets `human_takeover=True`, `assigned_operator`, `takeover_at`, and `state=HUMAN_HANDOFF` in the database. `ConversationOrchestrator` checks `human_takeover` on every incoming turn—persisting `CUSTOMER` messages while returning `[]` so AI stays silent. Operator messages (`POST .../messages`) appear in the same thread (`HUMAN`), and `POST .../release` restores AI processing (`released_at`).

### 9. How would you measure success during week one?
Track five leading operational indicators directly on the Ops Dashboard (`GET /api/ops/metrics`):
1. **Outreach Coverage & Speed:** % of open NDRs contacted within 30 minutes (`first_outreach_at - attempted_at`).
2. **Rescue Conversion Rate:** `rescued / contacted` across `reattempt`, `address_update`, and `prepaid`.
3. **Human Handoff & Ambiguity Rate:** % of conversations requiring `HUMAN_HANDOFF` or `NEEDS_HUMAN_REVIEW`.
4. **Zero Compliance Violations:** 0 post-`STOP` messages, 0 duplicate reattempts, 0 discount promises.
5. **AI Cost / Rescue:** Verify `< INR 10` unit economics once live Gemini + WhatsApp BSP billing is active.

### 10. How would you scale this to 2,000 brands?
- **Implemented today:** Brand-aware `brand_configs` table (`tone`, `supported_languages`, `allowed_actions`, `reminder_after_seconds`) and per-tenant key rate limiting.
- **Scale path (future):** Partition/shard `NdrPoller` and `OutboxService` workers by tenant/brand API key (since rate limits are 30 req/min *per key*), move `_CONV_LOCKS` / `_AWB_LOCKS` and rate-limit buckets to Redis for multi-pod horizontal scaling, and store per-brand WhatsApp Business templates and webhooks in `brand_configs`.

### 11. What would you improve in a four-week pilot?
- Replace the web chat adapter with a production WhatsApp BSP webhook (Gupshup/Interakt/Meta Cloud API) with template-message approval for initial outreach.
- Add `POST /v1/webhooks` ingestion alongside polling for sub-minute outreach latency.
- Run A/B tests on Hinglish vs. regional-script outreach when `preferred_language` is `null` (using destination city priors like Chennai/Coimbatore -> Tamil, Lucknow/Patna -> Hindi/Hinglish).
- Add prepaid payment-completion webhook tracking to measure actual UPI payment completion rate after `PREPAID_PENDING`.

### 12. What are the current limitations?
- **PostgreSQL Live Run:** Docker Desktop engine was stopped during verification; migrations `0001`–`0003` and tests ran on `sqlite+aiosqlite` rather than a live PostgreSQL instance.
- **Live Gemini API Key:** `GEMINI_API_KEY` was not configured; the 300-case benchmark ran using `DeterministicNluProvider` (`LLM_PROVIDER=fallback`), so live Gemini latency/token metrics remain to be measured.
- **Single-Process Eval Key Map:** `app.state.eval_tms_keys` is in-memory; multi-worker deployments require Redis or DB-encrypted key storage for eval sessions.
