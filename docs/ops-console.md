# Dellivery NDR Rescue — Operations Command Center

## Overview
The Operations Command Center is a Next.js + TypeScript enterprise console backed by FastAPI and PostgreSQL/SQLite. It gives Dellivery's Gurugram NDR desk full visibility into automated multilingual outreach, verified TMS write-backs, chronological shipment timelines, and real-time human takeover.

## Pages & Capabilities
1. **Overview (`/`)**
   - Live metrics from `GET /api/ops/metrics`: Total NDR Shipments, Customers Contacted, In Progress, Successfully Resolved, Rescued %, RTO Confirmed, Pending Human Ops, Avg Resolution Time, Estimated RTO Cost Avoided (explicitly marked as estimate), and AI Cost / Rescue (target `< ₹10`).
   - Visualizations: Daily Shipment Rescue Trend, NDR Reason Distribution, Resolution Outcome Distribution, Language Distribution, and Recent Operational Activity.
2. **Live NDR Shipment Queue (`/shipments`)**
   - Server-side paginated & sortable table (`GET /api/ops/shipments`) with AWB search and filters by NDR reason, conversation state, brand, language, city, payment mode, ownership (`AI` / `HUMAN`), and date range.
   - Displays masked customer identifiers (`******1521`) — never raw phone numbers.
3. **Shipment Event Timeline (`/shipments/[awb]`)**
   - Chronological event timeline (`GET /api/ops/shipments/{awb}/timeline`) reconstructed from persisted `ndr_events`, `messages`, `tms_write_outbox`, `audit_logs`, and `opt_outs`.
4. **Conversation Management (`/conversations` & `/conversations/[id]`)**
   - Visually separates `CUSTOMER`, `AI`, `HUMAN` (operator), and `SYSTEM` messages with 4s live polling.
   - **Human Takeover / Release (`POST /takeover`, `/release`, `/messages`):** Taking over pauses AI replies immediately in the backend while still storing incoming customer messages; releasing restores AI handling.
5. **Brand Rules (`/brands`)**
   - Per-brand tone, supported languages, allowed rescue actions, and reminder settings (`GET/PUT /api/ops/brands`) with non-overridable safety policies (`STOP`, no discounts/refunds, no double-booking, PII redaction).
6. **Customer Web Chat (`/chat`)**
   - Mobile-friendly WhatsApp-style web chat connected to the live conversation engine (`/api/ops/chat/start` and `/api/ops/chat/{id}/messages`) with live polling so operator messages appear during takeover.

## Metric Formulas (Actual vs. Estimate)
- **Contacted:** Unique AWBs with at least one outbound `AI` or `HUMAN` message.
- **Resolved:** Unique AWBs with a verified successful supported outcome (`reattempt`, `address`, `payment-mode`, `rto`).
- **Rescued:** Unique AWBs with `tms_write_outbox.status = 'SUCCEEDED'` for `reattempt`, `address`, or `payment-mode` (never counting pending or ambiguous writes).
- **Rescued %:** `(rescued / contacted) * 100`.
- **Time to Resolve:** `resolved_at - first_outreach_at`.
- **Estimated RTO Savings (Estimate):** `rescued * ESTIMATED_RTO_COST_INR` (default `₹175`).
