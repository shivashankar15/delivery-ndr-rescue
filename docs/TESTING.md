# Testing & Verification Report

All checks listed below were executed and directly observed against the current codebase (before documentation-only commits, we re-verify test suites prior to final push).

## 1. Test Suites Summary

| Layer | Command | Latest Observed Result | Environment / Test Doubles |
|---|---|---|---|
| **Rust Gateway (`tms-gateway/`)** | `cargo fmt --check`, `cargo clippy --all-targets --offline -- -D warnings`, `cargo test --offline`, `cargo build --release --offline` | **15 passed, 0 failed**, 0 warnings, release build succeeded (`0` errors) | Local Windows MSVC (`vcvars64.bat`); mocked upstream TMS via `wiremock` |
| **Python Backend Unit & Hybrid Integration (`backend/tests`)** | `pytest tests -q` | **53 passed, 1 skipped** (`test_sandbox_integration.py` skipped when `RUN_SANDBOX_TESTS` unset) | Async SQLite + `respx` + cross-process live `tms-gateway.exe` TCP server (`test_rust_gateway_cross_process.py`) |
| **Live PostgreSQL 16 Migrations & Concurrency** | `alembic upgrade head` (`0001`→`0003`) + `RUN_POSTGRES_TESTS=1 pytest tests/test_postgres_verification.py -v` | **1 passed, 0 failed** (`0.43s`) | Live `postgres:16-alpine` Docker container (`localhost:5433/dellivery_ndr_test`); verified all 9 tables, `TIMESTAMPTZ`, unique constraints, and `SELECT ... FOR UPDATE SKIP LOCKED` across 2 concurrent sessions |
| **Live Official CloudFront TMS Sandbox** | `RUN_SANDBOX_TESTS=1 pytest tests/test_sandbox_integration.py -v` | **1 passed, 0 failed** (`8.16s`) | Live `https://d2fx6o52qv8n2b.cloudfront.net` isolated sandbox tenant; observed real HTTP 500 auto-retry recovery, prepaid link, reattempt, and opt-out flows |
| **Live Docker Hybrid E2E (`backend` -> `tms-gateway` -> CloudFront -> PostgreSQL 16)** | Live HTTP calls to `http://localhost:8000/api/eval/conversations` + `/api/ops/*` + `/healthz` + `/readyz` + `http://localhost:3000/` | **Verified (`200 OK`, `RESOLVED`)** | Real 4-container Docker Compose stack (`TMS_GATEWAY_MODE=rust`); confirmed `tms-gateway` logged only `awb_hash` and routed Hinglish reattempt confirmation end-to-end |
| **Frontend (`frontend/`)** | `npm test`, `npm run typecheck`, `npm run build` | **4/4** Node tests passed, **0** TS errors, **8/8** routes built | Node built-in test runner + `tsc --noEmit` + Next.js production build |
| **300-Case Evaluation Benchmark** | `python -m app.evaluation.runner --dataset sample_conversations.jsonl` | **300/300 passed (100.0%)**, response quality policy **100.0%** | `LLM_PROVIDER=fallback` (`DeterministicNluProvider`) + `InMemorySandboxTmsTransport` against untouched 300-record dataset |

## 2. Explicit Mock / Unverified Boundaries
- **Live Cloud Gemini (`GEMINI_API_KEY`):** Not configured in `.env`. Gemini structured JSON parsing, malformed-JSON handling, and PII redaction prior to prompt transmission were verified via mocked unit tests (`test_phase4_failure_injection.py`), **not** live Google Gemini API calls.
- **Live Pilot Outcomes:** Pilot KPI targets (`< 24%` RTO, `> 70%` reattempt success, `< ₹10` cost) are design goals from the brief, not measured production pilot metrics.
