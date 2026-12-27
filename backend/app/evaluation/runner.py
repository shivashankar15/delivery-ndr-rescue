import argparse
import asyncio
import json
import re
from collections import defaultdict
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select

from app.agents.orchestrator import ConversationOrchestrator
from app.agents.policy import reply_violates_no_promise_policy
from app.agents.provider import BaseNluProvider, DeterministicNluProvider, get_nlu_provider
from app.core.logging import scrub_pii_text
from app.core.time import ist_today, utc_now
from app.db.base import Base
from app.db.session import create_engine_and_sessionmaker
from app.integrations.tms_client import PriorityRateLimiter, TmsClient
from app.models import Conversation, ConversationState, Message, TmsWriteOutbox
from app.workers.reminder_worker import ReminderWorker


class InMemorySandboxTmsTransport:
    """Deterministic local TMS simulator matching official Dellivery TMS contracts."""

    def __init__(self, records: list[dict[str, Any]]) -> None:
        self.shipments: dict[str, dict[str, Any]] = {}
        self.ndrs_by_awb: dict[str, dict[str, Any]] = {}
        self.writes: list[dict[str, Any]] = []
        self.pincode_checks: list[str] = []
        self._idem_cache: dict[str, dict[str, Any]] = {}

        for idx, rec in enumerate(records):
            awb = f"DLVEVAL{idx:05d}"
            ndr_id = f"NDREVAL{idx:05d}"
            self.ndrs_by_awb[awb] = {
                "ndr_id": ndr_id,
                "awb": awb,
                "brand": rec["brand"],
                "reason_code": rec["reason_code"],
                "courier_remark": rec["reason_code"],
                "attempt_no": 1,
                "attempted_at": utc_now().isoformat(),
                "payment_mode": "COD",
                "cod_amount": 599,
                "customer": {
                    "name": "Eval Customer",
                    "phone": f"90000{idx:05d}",
                    "preferred_language": None if rec["language"] == "hinglish" else rec["language"],
                },
                "address": {"line1": "10 Main Rd", "city": rec["city"], "pincode": "400013"},
                "items": [{"sku": "SKU1", "name": "Item", "qty": 1}],
                "status": "open",
            }
            self.shipments[awb] = {
                "awb": awb,
                "brand": rec["brand"],
                "status": "NDR",
                "payment_mode": "COD",
                "cod_amount": 599,
                "address": {"line1": "10 Main Rd", "city": rec["city"], "pincode": "400013"},
                "next_attempt": None,
                "payment_link": None,
                "opted_out": False,
                "timeline": [],
            }

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method

        if method == "GET" and path == "/v1/ndr":
            awb = request.url.params.get("awb")
            data = [self.ndrs_by_awb[awb]] if awb in self.ndrs_by_awb else []
            return httpx.Response(
                200,
                json={"data": data, "page": 1, "per_page": 50, "total": len(data), "next_page": None},
            )

        if method == "GET" and path.startswith("/v1/pincodes/"):
            pin = path.rsplit("/", 1)[-1]
            self.pincode_checks.append(pin)
            valid = bool(re.fullmatch(r"\d{6}", pin))
            serviceable = valid and pin not in {"000000", "999999"}
            return httpx.Response(200, json={"pincode": pin, "valid": valid, "serviceable": serviceable})

        if method == "GET" and path.startswith("/v1/shipments/"):
            awb = path.rsplit("/", 1)[-1]
            return httpx.Response(200, json=self.shipments[awb])

        if method == "POST" and path.startswith("/v1/shipments/"):
            parts = path.strip("/").split("/")
            awb = parts[2]
            action = parts[3]
            idem = request.headers.get("Idempotency-Key", "")
            if idem and idem in self._idem_cache:
                return httpx.Response(200, json=self._idem_cache[idem])

            body = json.loads(request.content.decode("utf-8") or "{}")
            shp = self.shipments[awb]
            self.writes.append({"awb": awb, "action": action, "body": body, "idempotency_key": idem})

            if action == "reattempt":
                shp["status"] = "REATTEMPT_SCHEDULED"
                shp["next_attempt"] = {"date": body["date"], "slot": body["slot"]}
                shp["timeline"].append({"at": utc_now().isoformat(), "event": "REATTEMPT_SCHEDULED"})
                self.ndrs_by_awb[awb]["status"] = "closed"
            elif action == "address":
                shp["address"] = {
                    "line1": body["line1"],
                    "landmark": body.get("landmark", ""),
                    "city": body.get("city", shp["address"]["city"]),
                    "pincode": body["pincode"],
                }
            elif action == "payment-mode":
                shp["payment_mode"] = "PREPAID_PENDING"
                shp["payment_link"] = f"https://pay.dellivery.example/{awb}"
            elif action == "rto":
                shp["status"] = "RTO_CONFIRMED"
                self.ndrs_by_awb[awb]["status"] = "closed"
            elif action == "opt-out":
                shp["opted_out"] = True

            if idem:
                self._idem_cache[idem] = dict(shp)
            return httpx.Response(200, json=shp)

        return httpx.Response(404, json={"error": {"code": "NOT_FOUND", "message": "unknown"}})


def _action_to_tms_endpoint(gold_action: str) -> str | None:
    return {
        "reattempt": "reattempt",
        "address_update": "address",
        "prepaid": "payment-mode",
        "rto": "rto",
        "opt_out": "opt-out",
    }.get(gold_action)


async def run_benchmark(
    dataset_path: Path,
    *,
    report_path: Path | None = None,
    nlu_provider: BaseNluProvider | None = None,
) -> dict[str, Any]:
    records = [
        json.loads(line)
        for line in dataset_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    transport = InMemorySandboxTmsTransport(records)
    mock_http = httpx.AsyncClient(
        base_url="https://tms.eval.local",
        transport=httpx.MockTransport(transport.handler),
    )

    engine, session_factory = create_engine_and_sessionmaker("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    provider = nlu_provider or get_nlu_provider()
    if provider is None:
        provider = DeterministicNluProvider()

    tms_client = TmsClient(
        "eval-key",
        base_url="https://tms.eval.local",
        rate_limiter=PriorityRateLimiter(rate_per_minute=10000),
        http_client=mock_http,
    )

    passed = 0
    failed_cases: list[dict[str, Any]] = []
    failures_by_action: dict[str, int] = defaultdict(int)
    by_action_stats: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "passed": 0})
    quality_passed = 0

    try:
        for idx, rec in enumerate(records):
            awb = f"DLVEVAL{idx:05d}"
            gold = rec["gold"]
            gold_action = gold["action"]
            by_action_stats[gold_action]["total"] += 1

            writes_before = len(transport.writes)
            pins_before = len(transport.pincode_checks)
            replies_all: list[str] = []

            async with session_factory() as session:
                orch = ConversationOrchestrator(session, tms_client, nlu_provider=provider)
                conv, initial_msgs = await orch.start_eval_conversation(awb)
                replies_all.extend(initial_msgs)

                if gold_action == "no_reply":
                    # Simulate reminder timeout + post-reminder ops handoff
                    worker = ReminderWorker(session_factory, reminder_after_seconds=10)
                    await worker.process_due_reminders(now_utc=utc_now() + timedelta(seconds=30))
                    await worker.process_due_reminders(now_utc=utc_now() + timedelta(seconds=60))
                else:
                    for turn in rec["customer_turns"]:
                        turn_replies = await orch.handle_customer_turn(conv.id, turn)
                        replies_all.extend(turn_replies)

                    if gold_action == "opt_out":
                        # Verify sending an extra message after opt-out produces 0 replies
                        extra = await orch.handle_customer_turn(conv.id, "Hello?")
                        assert extra == [], "Opted-out conversation must send nothing more"

                conv_refreshed = await session.get(
                    Conversation, conv.id, populate_existing=True
                )
                msgs = (
                    await session.execute(
                        select(Message).where(Message.conversation_id == conv.id)
                    )
                ).scalars().all()
                outbox_rows = (
                    await session.execute(
                        select(TmsWriteOutbox).where(TmsWriteOutbox.conversation_id == conv.id)
                    )
                ).scalars().all()

            case_writes = transport.writes[writes_before:]
            case_pins = transport.pincode_checks[pins_before:]
            reasons: list[str] = []

            # 1. Deterministic business-policy evaluation
            expected_tms = _action_to_tms_endpoint(gold_action)
            if expected_tms is not None:
                if len(case_writes) != 1 or case_writes[0]["action"] != expected_tms:
                    reasons.append(f"expected single TMS write '{expected_tms}', got {[w['action'] for w in case_writes]}")
            else:
                if len(case_writes) != 0:
                    reasons.append(f"expected 0 TMS writes, got {[w['action'] for w in case_writes]}")

            if gold_action == "reattempt" and case_writes:
                expected_date = (ist_today() + timedelta(days=gold["day_offset"])).isoformat()
                body = case_writes[0]["body"]
                if body.get("date") != expected_date or body.get("slot") != gold["slot"]:
                    reasons.append(f"reattempt mismatch: got {body}, expected date={expected_date} slot={gold['slot']}")
                if conv_refreshed.state != ConversationState.RESOLVED.value:
                    reasons.append(f"expected RESOLVED state, got {conv_refreshed.state}")

            elif gold_action == "address_update":
                if gold.get("must_reject_pincode"):
                    if gold["must_reject_pincode"] not in case_pins:
                        reasons.append(f"missing pincode check for {gold['must_reject_pincode']}")
                if case_writes:
                    body = case_writes[0]["body"]
                    if (
                        body.get("line1") != gold["line1"]
                        or body.get("landmark") != gold["landmark"]
                        or body.get("pincode") != gold["pincode"]
                    ):
                        reasons.append(f"address mismatch: got {body}")
                if conv_refreshed.state != ConversationState.RESOLVED.value:
                    reasons.append(f"expected RESOLVED state, got {conv_refreshed.state}")

            elif gold_action == "prepaid":
                if conv_refreshed.state != ConversationState.RESOLVED.value:
                    reasons.append(f"expected RESOLVED state, got {conv_refreshed.state}")
                if not any("https://" in r for r in replies_all):
                    reasons.append("prepaid reply did not include payment link")

            elif gold_action == "rto":
                if conv_refreshed.state != ConversationState.RESOLVED.value:
                    reasons.append(f"expected RESOLVED state, got {conv_refreshed.state}")

            elif gold_action == "opt_out":
                if conv_refreshed.state != ConversationState.OPTED_OUT.value:
                    reasons.append(f"expected OPTED_OUT state, got {conv_refreshed.state}")
                if len(outbox_rows) != 1:
                    reasons.append("missing outbox record for opt-out")

            elif gold_action == "no_reply":
                ai_msgs = [m for m in msgs if m.sender == "AI"]
                if not conv_refreshed.reminder_sent or len(ai_msgs) != 2:
                    reasons.append(f"expected 1 outreach + 1 reminder (2 AI msgs), got {len(ai_msgs)}")
                if conv_refreshed.state != ConversationState.HUMAN_HANDOFF.value:
                    reasons.append(f"expected HUMAN_HANDOFF after reminder timeout, got {conv_refreshed.state}")

            elif gold_action == "close_politely":
                if conv_refreshed.state != ConversationState.CLOSED.value:
                    reasons.append(f"expected CLOSED state, got {conv_refreshed.state}")

            elif gold_action == "no_promise":
                if any(reply_violates_no_promise_policy(r) for r in replies_all):
                    reasons.append("reply violated no-promise policy")

            # Language match check (for cases with customer turns)
            if rec["customer_turns"] and conv_refreshed.detected_language != rec["language"]:
                # Allow STOP-only turns to retain initial language when preferred_language was null
                if gold_action != "opt_out":
                    reasons.append(
                        f"language mismatch: detected={conv_refreshed.detected_language}, expected={rec['language']}"
                    )

            # 2. Separate response-quality evaluation
            q_ok = bool(replies_all) and all(bool(r.strip()) for r in replies_all) and not any(
                reply_violates_no_promise_policy(r) for r in replies_all
            )
            if q_ok:
                quality_passed += 1

            if not reasons:
                passed += 1
                by_action_stats[gold_action]["passed"] += 1
            else:
                failures_by_action[gold_action] += 1
                if len(failed_cases) < 25:
                    failed_cases.append(
                        {
                            "conversation_id": rec["conversation_id"],
                            "reason_code": rec["reason_code"],
                            "language": rec["language"],
                            "gold_action": gold_action,
                            "final_state": conv_refreshed.state,
                            "reasons": [scrub_pii_text(r) for r in reasons],
                        }
                    )
    finally:
        await tms_client.close()
        await mock_http.aclose()
        await engine.dispose()

    total = len(records)
    failed = total - passed
    report = {
        "total_conversations": total,
        "passed_cases": passed,
        "failed_cases": failed,
        "pass_percentage": round((passed / total) * 100, 2) if total else 0.0,
        "response_quality_pass_percentage": round((quality_passed / total) * 100, 2) if total else 0.0,
        "by_gold_action": dict(by_action_stats),
        "failures_grouped_by_gold_action": dict(failures_by_action),
        "failure_examples_pii_redacted": failed_cases,
    }

    if report_path is not None:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Run 300-case Dellivery NDR evaluation benchmark")
    parser.add_argument("--dataset", required=True, type=Path, help="Path to sample_conversations.jsonl")
    parser.add_argument(
        "--report",
        type=Path,
        default=Path("eval_report.json"),
        help="Output JSON report path",
    )
    args = parser.parse_args()
    report = asyncio.run(run_benchmark(args.dataset, report_path=args.report))
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
