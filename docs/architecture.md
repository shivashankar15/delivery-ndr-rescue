# System Architecture — Dellivery NDR Rescue Agent

## Overview
The system separates deterministic logistics/compliance business logic from AI NLU/NLG orchestration and resilient TMS integration:

```
+-----------------------+       +----------------------------------+
|  Next.js Ops Console  | <---> |  FastAPI Backend (app/)          |
|  (TypeScript/React)   |       |  - Eval API (/api/eval/...)      |
+-----------------------+       |  - Ops API / Health (/healthz)   |
                                |  - Agent Orchestrator (agents/)  |
                                |  - Outbox + Poller (services/)   |
                                +---------+--------------+---------+
                                          |              |
                          +---------------+              +----------------+
                          v                              v                |
                +-------------------+          +-------------------+      |
                |  PostgreSQL 16    |          |   Gemini API      |      |
                |  (7 core tables)  |          |  (PII-scrubbed)   |      |
                +-------------------+          +-------------------+      |
                                                                          v
                                                               +---------------------+
                                                               | Dellivery TMS API   |
                                                               | (25 rpm token-bucket|
                                                               |  + idempotency)     |
                                                               +---------------------+
```

## Core Design Principles
1. **Idempotent Write Outbox & Reconciliation:** Every TMS mutation is persisted in `tms_write_outbox` with a deterministic `Idempotency-Key` before execution. On timeout or ambiguous failure, the service reconciles shipment state/timeline via `GET /v1/shipments/{awb}` and flags `NEEDS_HUMAN_REVIEW` if unresolved—never inventing a new idempotency key for a retry.
2. **Priority Rate-Limit Sharing:** A shared async token bucket targets 25 req/min (below the 30 req/min limit) with priority queues so live evaluation/customer write-backs preempt background NDR polling.
3. **Open-NDR Drift Protection:** `POST /address`, `POST /payment-mode`, and `POST /opt-out` leave `GET /v1/ndr` `status="open"`. Local `conversations` and `opt_outs` tables ensure resolved/opted-out shipments are never re-messaged.
4. **PII-Conscious Logging & Prompts:** Phone numbers and full addresses are scrubbed by a logging filter and omitted from third-party LLM prompts.
