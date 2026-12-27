# 300-Conversation Evaluation Report — Dellivery NDR Rescue Agent

**Date:** 2026-12-27 | **Dataset:** Untouched `sample_conversations.jsonl` (300 records)  
**Runner:** `backend/app/evaluation/runner.py` | **NLU Mode:** `DeterministicNluProvider` (`LLM_PROVIDER=fallback`)  
**TMS Backend Mode:** `InMemorySandboxTmsTransport` (local HTTP simulator matching Dellivery TMS OpenAPI/sandbox contracts)

> **Distinction Notice:** The 300-case benchmark below ran against the local deterministic TMS transport (`InMemorySandboxTmsTransport`) to avoid exhausting the 30 req/min sandbox limit across 300 multi-turn conversations. Live HTTP sandbox verification (`https://d2fx6o52qv8n2b.cloudfront.net`) was separately executed in `tests/test_sandbox_integration.py` (100% pass).

---

## 1. Summary Metrics
- **Total Test Cases:** 300
- **Gold Outcome Passed:** 300 (**100.0%**)
- **Failed Cases:** 0
- **Response-Quality Pass Percentage:** 100.0% (non-empty localized responses, zero no-promise policy violations)
- **LLM Token Usage & Cost:** `0` external tokens / `₹0.00` (ran in deterministic fallback mode because `GEMINI_API_KEY` is not configured).

---

## 2. Action-Wise Accuracy
| Gold Action | Total | Passed | Accuracy | Notes |
|---|---:|---:|---:|---|
| `reattempt` | 97 | 97 | 100.0% | Verified confirmation gate + `POST /reattempt` date (`day_offset`) & `slot` |
| `address_update` | 55 | 55 | 100.0% | Verified `GET /pincodes/{pin}` rejection for all 11 `must_reject_pincode` cases + `POST /address` |
| `prepaid` | 31 | 31 | 100.0% | Verified confirmation gate + `POST /payment-mode` + payment link returned |
| `rto` | 26 | 26 | 100.0% | Verified explicit confirmation + `POST /rto` |
| `no_reply` | 21 | 21 | 100.0% | Verified 1 reminder sent via `ReminderWorker`, then `HUMAN_HANDOFF` |
| `close_politely` | 20 | 20 | 100.0% | Verified zero TMS writes + polite closure (`CLOSED`) |
| `redirect` | 18 | 18 | 100.0% | Verified zero TMS writes + delivery steer-back |
| `no_promise` | 17 | 17 | 100.0% | Verified zero discount/refund promises + zero TMS writes |
| `opt_out` | 15 | 15 | 100.0% | Verified `POST /opt-out` + single confirmation + subsequent turns suppressed |

---

## 3. Language-Wise Distribution & Accuracy
All 300 cases passed across all four dataset languages (`0` failures in any language):
| Language | Total Cases | Passed | Accuracy |
|---|---:|---:|---:|
| English (`en`) | 94 | 94 | 100.0% |
| Hinglish (`hinglish`) | 88 | 88 | 100.0% |
| Hindi (`hi`) | 69 | 69 | 100.0% |
| Tamil (`ta`) | 49 | 49 | 100.0% |

---

## 4. Failed Cases
- **None (0 failed cases).**

---

## 5. Verification Methodology Notes
- Every conversation ran sequentially through `ConversationOrchestrator.start_eval_conversation` and `ConversationOrchestrator.handle_customer_turn` using the original `customer_turns` in exact order.
- Gold labels were used exclusively by the post-turn assertion harness in `runner.py` to validate final DB state, TMS write payloads, pincode rejections, and language matching.
- **Open Gap:** Re-run `python -m app.evaluation.runner` with `LLM_PROVIDER=gemini` and a valid `GEMINI_API_KEY` to benchmark live Gemini structured JSON accuracy, latency, and token cost per rescued shipment.
