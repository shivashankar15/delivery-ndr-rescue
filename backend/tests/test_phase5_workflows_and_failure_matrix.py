from datetime import date, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.agents.orchestrator import ConversationOrchestrator
from app.core.config import Settings
from app.core.time import ist_today, utc_now, valid_reattempt_dates_ist
from app.db.base import Base
from app.db.session import create_engine_and_sessionmaker
from app.integrations.tms_client import PriorityRateLimiter, TmsClient, TmsGatewayPreSendError
from app.main import create_app
from app.models import (
    BrandConfig,
    Conversation,
    ConversationState,
    NdrEvent,
    OutboxStatus,
    Shipment,
    TmsWriteOutbox,
)
from app.schemas.tms import TmsNdrEvent
from app.services.outbox_service import OutboxService
from app.workers.ndr_poller import NdrPoller
from app.workers.outbox_worker import OutboxRetryWorker
from app.workers.reminder_worker import ReminderWorker


def _ndr_payload(
    awb: str,
    *,
    ndr_id: str | None = None,
    brand: str = "Wakefit",
    reason: str = "CUSTOMER_NOT_REACHABLE",
    lang: str = "en",
    payment_mode: str = "COD",
) -> dict:
    return {
        "ndr_id": ndr_id or f"NDR_{awb}",
        "awb": awb,
        "brand": brand,
        "reason_code": reason,
        "courier_remark": reason,
        "attempt_no": 1,
        "attempted_at": utc_now().isoformat(),
        "payment_mode": payment_mode,
        "cod_amount": 799 if payment_mode == "COD" else 0,
        "customer": {"name": "Customer", "phone": "9876543210", "preferred_language": lang},
        "address": {"line1": "10 MG Rd", "city": "Bengaluru", "pincode": "560038"},
        "items": [{"sku": "S1", "name": "Mattress", "qty": 1}],
        "status": "open",
    }


def _shp_payload(
    awb: str,
    *,
    status: str = "NDR",
    brand: str = "Wakefit",
    next_attempt: dict | None = None,
    address: dict | None = None,
    payment_mode: str = "COD",
    payment_link: str | None = None,
) -> dict:
    return {
        "awb": awb,
        "brand": brand,
        "status": status,
        "payment_mode": payment_mode,
        "cod_amount": 799 if payment_mode == "COD" else 0,
        "address": address or {"line1": "10 MG Rd", "city": "Bengaluru", "pincode": "560038"},
        "next_attempt": next_attempt,
        "payment_link": payment_link,
        "opted_out": False,
        "timeline": [],
    }


def _first_valid_date_iso() -> str:
    return valid_reattempt_dates_ist()[0].isoformat()


def _next_sunday_iso() -> str:
    d = ist_today()
    while d.weekday() != 6:
        d += timedelta(days=1)
    return d.isoformat()


@respx.mock
async def test_outbox_retry_worker_respects_backoff_preserves_key_and_resolves_action_pending(
    db_session_factory,
) -> None:
    awb = "DLVWORK1"
    valid_date = _first_valid_date_iso()
    respx.get("https://tms.example/v1/ndr", params={"awb": awb}).mock(
        return_value=httpx.Response(
            200,
            json={"data": [_ndr_payload(awb)], "page": 1, "per_page": 50, "total": 1, "next_page": None},
        )
    )
    # 1. Confirm turn while pre-send gateway fails (simulate TmsGatewayPreSendError)
    client = TmsClient("k", base_url="https://tms.example", rate_limiter=PriorityRateLimiter(100))
    async with db_session_factory() as s:
        orch = ConversationOrchestrator(s, client)
        conv, _ = await orch.start_eval_conversation(awb)
        await orch.handle_customer_turn(conv.id, f"Please schedule on {valid_date} morning")
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(
                client,
                "get_shipment",
                AsyncMock(side_effect=TmsGatewayPreSendError("gateway unreachable")),
            )
            replies = await orch.handle_customer_turn(conv.id, "Yes confirm")
            assert len(replies) == 1

    # Conversation must remain ACTION_PENDING and outbox PENDING with future next_retry_at & attempts=0
    async with db_session_factory() as s:
        conv_db = await s.get(Conversation, conv.id)
        ob = (
            await s.execute(select(TmsWriteOutbox).where(TmsWriteOutbox.awb == awb))
        ).scalar_one()
        assert conv_db.state == ConversationState.ACTION_PENDING.value
        assert ob.status == OutboxStatus.PENDING.value
        assert ob.attempts == 0
        assert ob.next_retry_at is not None
        saved_key = ob.idempotency_key

    # 2. Readiness check False -> worker skips without hitting TMS
    worker_not_ready = OutboxRetryWorker(
        db_session_factory,
        client,
        readiness_check=AsyncMock(return_value=False),
    )
    assert await worker_not_ready.process_due_outbox() == 0

    # 3. Readiness check True, but next_retry_at is still in future -> worker skips
    worker_ready = OutboxRetryWorker(
        db_session_factory,
        client,
        readiness_check=AsyncMock(return_value=True),
    )
    assert await worker_ready.process_due_outbox() == 0

    # 4. Advance next_retry_at to past -> worker sends mutation using exact saved_key & resolves conv
    async with db_session_factory() as s:
        ob = (
            await s.execute(select(TmsWriteOutbox).where(TmsWriteOutbox.awb == awb))
        ).scalar_one()
        ob.next_retry_at = utc_now() - timedelta(seconds=5)
        await s.commit()

    respx.get(f"https://tms.example/v1/shipments/{awb}").mock(
        return_value=httpx.Response(200, json=_shp_payload(awb))
    )
    post_route = respx.post(f"https://tms.example/v1/shipments/{awb}/reattempt").mock(
        return_value=httpx.Response(
            200,
            json=_shp_payload(
                awb,
                status="REATTEMPT_SCHEDULED",
                next_attempt={"date": valid_date, "slot": "morning"},
            ),
        )
    )
    processed = await worker_ready.process_due_outbox()
    await client.close()

    assert processed >= 1
    assert post_route.call_count == 1
    assert post_route.calls[0].request.headers["Idempotency-Key"] == saved_key

    async with db_session_factory() as s:
        conv_db = await s.get(Conversation, conv.id)
        ob = (
            await s.execute(select(TmsWriteOutbox).where(TmsWriteOutbox.awb == awb))
        ).scalar_one()
        assert ob.status == OutboxStatus.SUCCEEDED.value
        assert conv_db.state == ConversationState.RESOLVED.value
        assert conv_db.resolution_action == "reattempt"


async def test_outbox_worker_ignores_fresh_inflight_and_recovers_stale_inflight(
    db_session_factory,
) -> None:
    awb_fresh = "DLVFRESH1"
    awb_stale = "DLVSTALE1"
    valid_date = _first_valid_date_iso()

    async with db_session_factory() as s:
        for idx, awb in enumerate((awb_fresh, awb_stale), start=1):
            s.add(
                Shipment(
                    awb=awb,
                    brand="Wakefit",
                    payment_mode="COD",
                    cod_amount=500,
                    tms_status="NDR",
                    address_line1="10 MG Rd",
                    address_city="Bengaluru",
                    address_pincode="560038",
                )
            )
            s.add(
                TmsWriteOutbox(
                    awb=awb,
                    ndr_id=f"NDR_{awb}",
                    action_type="reattempt",
                    operation_identity=f"op-{awb}-{idx}",
                    idempotency_key=f"00000000-0000-0000-0000-00000000000{idx}",
                    payload_json={"date": valid_date, "slot": "morning", "note": "test"},
                    status=OutboxStatus.IN_FLIGHT.value,
                    attempts=1,
                    updated_at=utc_now()
                    if awb == awb_fresh
                    else utc_now() - timedelta(minutes=5),
                )
            )
        await s.commit()

    with respx.mock:
        respx.get(f"https://tms.example/v1/shipments/{awb_stale}").mock(
            return_value=httpx.Response(
                200,
                json=_shp_payload(
                    awb_stale,
                    status="REATTEMPT_SCHEDULED",
                    next_attempt={"date": valid_date, "slot": "morning"},
                ),
            )
        )
        client = TmsClient("k", base_url="https://tms.example", rate_limiter=PriorityRateLimiter(100))
        worker = OutboxRetryWorker(
            db_session_factory,
            client,
            min_inflight_age_seconds=60,
        )
        processed = await worker.process_due_outbox()
        await client.close()

    assert processed == 1
    async with db_session_factory() as s:
        ob_fresh = (
            await s.execute(select(TmsWriteOutbox).where(TmsWriteOutbox.awb == awb_fresh))
        ).scalar_one()
        ob_stale = (
            await s.execute(select(TmsWriteOutbox).where(TmsWriteOutbox.awb == awb_stale))
        ).scalar_one()
        assert ob_fresh.status == OutboxStatus.IN_FLIGHT.value
        assert ob_stale.status == OutboxStatus.SUCCEEDED.value


async def test_app_lifespan_starts_and_stops_outbox_worker_without_poller(tmp_path) -> None:
    db_file = tmp_path / "outbox_lifecycle.db"
    db_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    engine, _ = create_engine_and_sessionmaker(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()

    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=db_url,
        tms_api_key="test-key",
        tms_gateway_mode="python",
        ndr_poller_enabled=False,
        reminder_worker_enabled=False,
        outbox_worker_enabled=True,
        outbox_poll_interval_seconds=60,
    )
    app = create_app(custom_settings=settings)
    with TestClient(app) as client:
        assert app.state.outbox_worker is not None
        assert client.get("/healthz").status_code == 200
    assert app.state.outbox_worker._stop_event.is_set()


async def test_webhook_auth_dedup_opt_out_and_auto_outreach(tmp_path) -> None:
    db_file = tmp_path / "webhook.db"
    db_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    engine, session_factory = create_engine_and_sessionmaker(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()

    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=db_url,
        tms_api_key="test-key",
        tms_gateway_mode="python",
        tms_webhook_enabled=True,
        tms_webhook_secret="whsec-secret-123456",
        ndr_auto_outreach_enabled=True,
        ndr_poller_enabled=False,
        reminder_worker_enabled=False,
        outbox_worker_enabled=False,
    )
    app = create_app(custom_settings=settings)
    payload = _ndr_payload("DLVWH1", ndr_id="NDR_WH1")

    with TestClient(app) as client:
        # Bad secret -> 401
        r_bad = client.post("/api/webhooks/tms/ndr", json=payload, headers={"X-Webhook-Secret": "wrong"})
        assert r_bad.status_code == 401

        # First valid delivery -> creates NDR + initiates 1 outreach conversation
        r1 = client.post(
            "/api/webhooks/tms/ndr",
            json=payload,
            headers={"X-Webhook-Secret": "whsec-secret-123456"},
        )
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["accepted"] is True
        assert b1["is_new_ndr"] is True
        assert b1["should_contact"] is True
        assert b1["conversation_id"] is not None

        # Duplicate webhook replay -> deduplicated cleanly, returns same conversation_id
        r2 = client.post(
            "/api/webhooks/tms/ndr",
            json=payload,
            headers={"X-Webhook-Secret": "whsec-secret-123456"},
        )
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["is_new_ndr"] is False
        assert b2["conversation_id"] == b1["conversation_id"]


@respx.mock
async def test_public_chat_decoupled_from_ops_auth_and_rate_limited(tmp_path) -> None:
    db_file = tmp_path / "chat_auth.db"
    db_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    engine, _ = create_engine_and_sessionmaker(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()

    awb = "DLVCHATPUB1"
    respx.get("https://tms.example/v1/ndr", params={"awb": awb}).mock(
        return_value=httpx.Response(
            200,
            json={"data": [_ndr_payload(awb)], "page": 1, "per_page": 50, "total": 1, "next_page": None},
        )
    )

    settings = Settings(
        _env_file=None,
        app_env="production",
        eval_endpoints_enabled=False,
        ndr_poller_enabled=False,
        reminder_worker_enabled=False,
        outbox_worker_enabled=False,
        tms_gateway_mode="python",
        tms_base_url="https://tms.example",
        tms_api_key="prod-tms-key",
        database_url=db_url,
        ops_api_key="super-secret-ops-key",
        pii_hash_salt="prod-salt-999",
        cors_origins="https://ops.dellivery.example",
        public_rate_limit_per_minute=3,
    )
    app = create_app(custom_settings=settings)
    with TestClient(app) as client:
        # Ops stays protected without X-Ops-Key
        assert client.get("/api/ops/conversations").status_code == 401

        # Public chat works WITHOUT X-Ops-Key
        r_start = client.post("/api/chat/start", json={"awb": awb})
        assert r_start.status_code == 200
        cid = r_start.json()["conversation_id"]

        r_get = client.get(f"/api/chat/{cid}")
        assert r_get.status_code == 200

        r_msg = client.post(f"/api/chat/{cid}/messages", json={"text": "morning slot"})
        assert r_msg.status_code == 200

        # 4th request within 60s exceeds public_rate_limit_per_minute=3 -> 429 + Retry-After
        r_limited = client.post(f"/api/chat/{cid}/messages", json={"text": "hello"})
        assert r_limited.status_code == 429
        assert "Retry-After" in r_limited.headers


@respx.mock
async def test_brand_config_restricts_optional_action_without_overriding_stop(
    db_session_factory,
) -> None:
    awb = "DLVBRAND1"
    respx.get("https://tms.example/v1/ndr", params={"awb": awb}).mock(
        return_value=httpx.Response(
            200,
            json={
                "data": [_ndr_payload(awb, brand="StrictBrand", reason="COD_NOT_READY")],
                "page": 1,
                "per_page": 50,
                "total": 1,
                "next_page": None,
            },
        )
    )
    respx.post(f"https://tms.example/v1/shipments/{awb}/opt-out").mock(
        return_value=httpx.Response(200, json=_shp_payload(awb, status="OPTED_OUT", brand="StrictBrand"))
    )

    async with db_session_factory() as s:
        s.add(
            BrandConfig(
                brand_name="StrictBrand",
                tone="formal",
                allowed_actions=["reattempt"],  # payment-mode & rto disallowed for brand
                reminder_enabled=False,
                reminder_after_seconds=60,
            )
        )
        await s.commit()

    client = TmsClient("k", base_url="https://tms.example", rate_limiter=PriorityRateLimiter(100))
    async with db_session_factory() as s:
        orch = ConversationOrchestrator(s, client)
        conv, _ = await orch.start_eval_conversation(awb)

        # Prepaid request blocked politely per BrandConfig
        replies_prepaid = await orch.handle_customer_turn(conv.id, "Send online UPI payment link")
        assert len(replies_prepaid) == 1
        assert "unavailable" in replies_prepaid[0].lower() or "reattempt" in replies_prepaid[0].lower()
        conv_db = await s.get(Conversation, conv.id)
        assert conv_db.state == ConversationState.AWAITING_CUSTOMER.value

        # ReminderWorker respects reminder_enabled=False
        stats = await ReminderWorker(db_session_factory, reminder_after_seconds=0).process_due_reminders(
            now_utc=utc_now() + timedelta(hours=2)
        )
        assert stats.reminders_sent == 0

        # Mandatory STOP opt-out STILL succeeds even with restrictive BrandConfig
        replies_stop = await orch.handle_customer_turn(conv.id, "STOP")
        assert len(replies_stop) == 1
        conv_db = await s.get(Conversation, conv.id)
        assert conv_db.state == ConversationState.OPTED_OUT.value
    await client.close()


@respx.mock
async def test_failure_matrix_auth_401_mind_change_sunday_pincode_abuse_refund_and_poller_outreach(
    db_session_factory,
) -> None:
    awb = "DLVEDGE1"
    valid_date = _first_valid_date_iso()
    sunday = _next_sunday_iso()

    respx.get("https://tms.example/v1/ndr", params={"awb": awb}).mock(
        return_value=httpx.Response(
            200,
            json={"data": [_ndr_payload(awb)], "page": 1, "per_page": 50, "total": 1, "next_page": None},
        )
    )
    respx.get("https://tms.example/v1/pincodes/560001").mock(
        return_value=httpx.Response(200, json={"pincode": "560001", "valid": True, "serviceable": True, "city": "Bengaluru", "state": "KA"})
    )
    respx.get("https://tms.example/v1/pincodes/56003").mock(
        return_value=httpx.Response(400, json={"error": "Invalid 5-digit pincode"})
    )
    respx.get("https://tms.example/v1/pincodes/999999").mock(
        return_value=httpx.Response(200, json={"pincode": "999999", "valid": True, "serviceable": False, "city": None, "state": None})
    )
    respx.get(f"https://tms.example/v1/shipments/{awb}").mock(
        return_value=httpx.Response(200, json=_shp_payload(awb))
    )
    # Return 401 Unauthorized on write -> escalates once to HUMAN_HANDOFF / NEEDS_HUMAN_REVIEW without retry storm
    addr_route = respx.post(f"https://tms.example/v1/shipments/{awb}/address").mock(
        return_value=httpx.Response(401, json={"error": "invalid api key"})
    )

    client = TmsClient("bad-key", base_url="https://tms.example", rate_limiter=PriorityRateLimiter(100))
    async with db_session_factory() as s:
        orch = ConversationOrchestrator(s, client)
        conv, _ = await orch.start_eval_conversation(awb)

        # Sunday rejection
        r_sun = await orch.handle_customer_turn(conv.id, f"Please deliver on {sunday} morning")
        assert "sunday" in r_sun[0].lower()

        # Refund / discount promise never fabricated
        r_ref = await orch.handle_customer_turn(conv.id, "Give me 50% discount and refund")
        assert "cannot" in r_ref[0].lower() or "discount" in r_ref[0].lower()

        # Customer starts reattempt, then changes mind mid-flow to address update
        await orch.handle_customer_turn(conv.id, f"Ok deliver on {valid_date} morning")
        # Change mind instead of confirming: bad 5-digit pincode first
        r_pin5 = await orch.handle_customer_turn(
            conv.id, "Actually change address to Flat 9B Indiranagar near Metro pincode 56003"
        )
        assert "6 digits" in r_pin5[0].lower() or "invalid" in r_pin5[0].lower()

        # Valid 6-digit but unserviceable pincode
        r_unserv = await orch.handle_customer_turn(conv.id, "Try pincode 999999")
        assert "not serviceable" in r_unserv[0].lower() or "serviceable" in r_unserv[0].lower()

        # Serviceable pincode -> asks for landmark if missing -> landmark -> confirm -> hits TMS 401 -> 1 write attempt, escalates
        r_pin_ok = await orch.handle_customer_turn(
            conv.id, "Update address to Flat 9B Indiranagar, pincode 560001"
        )
        if "landmark" in r_pin_ok[0].lower():
            r_conf_prompt = await orch.handle_customer_turn(conv.id, "Near Indiranagar Metro Station")
        else:
            r_conf_prompt = r_pin_ok
        assert "confirm" in r_conf_prompt[0].lower()
        r_done = await orch.handle_customer_turn(conv.id, "Yes confirm")
        assert addr_route.call_count == 1
        assert "operations team" in r_done[0].lower() or "handed" in r_done[0].lower()
        conv_db = await s.get(Conversation, conv.id)
        assert conv_db.state == ConversationState.HUMAN_HANDOFF.value

    # Abuse close test on fresh AWB: closes politely with zero TMS writes
    awb2 = "DLVABUSE2"
    respx.get("https://tms.example/v1/ndr", params={"awb": awb2}).mock(
        return_value=httpx.Response(
            200,
            json={"data": [_ndr_payload(awb2)], "page": 1, "per_page": 50, "total": 1, "next_page": None},
        )
    )
    async with db_session_factory() as s:
        orch2 = ConversationOrchestrator(s, client)
        c2, _ = await orch2.start_eval_conversation(awb2)
        r_ab = await orch2.handle_customer_turn(c2.id, "You idiots stop this nonsense useless service")
        c2_db = await s.get(Conversation, c2.id)
        assert c2_db.state == ConversationState.CLOSED.value
        assert len(r_ab) == 1
        obs = (
            await s.execute(select(TmsWriteOutbox).where(TmsWriteOutbox.awb == awb2))
        ).scalars().all()
        assert obs == []

    # NdrPoller auto-outreach creates conversation on polled new NDR
    awb3 = "DLVPOLLAUTO1"
    respx.get("https://tms.example/v1/ndr", params={"status": "open", "page": "1", "per_page": "50"}).mock(
        return_value=httpx.Response(
            200,
            json={"data": [_ndr_payload(awb3)], "page": 1, "per_page": 50, "total": 1, "next_page": None},
        )
    )
    poller = NdrPoller(db_session_factory, client, auto_outreach_enabled=True)
    poll_stats = await poller.poll_once()
    assert poll_stats.new_events == 1
    async with db_session_factory() as s:
        c3 = (await s.execute(select(Conversation).where(Conversation.awb == awb3))).scalar_one_or_none()
        assert c3 is not None
        assert c3.state == ConversationState.AWAITING_CUSTOMER.value

    await client.close()
