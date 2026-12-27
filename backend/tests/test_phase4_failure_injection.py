import asyncio
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.agents.orchestrator import ConversationOrchestrator
from app.agents.provider import DeterministicNluProvider, GeminiNluProvider, NluContext
from app.core.config import Settings
from app.core.logging import PiiRedactingFormatter
from app.core.time import utc_now
from app.db.base import Base
from app.db.session import create_engine_and_sessionmaker
from app.integrations.tms_client import PriorityRateLimiter, TmsClient
from app.main import create_app
from app.models import (
    Conversation,
    ConversationState,
    NdrEvent,
    OutboxStatus,
    Shipment,
    TmsWriteOutbox,
)
from app.schemas.tms import TmsNdrEvent
from app.services.ndr_ingestion import NdrIngestionService
from app.services.outbox_service import OutboxService


def _ndr_payload(awb: str, reason: str = "CUSTOMER_NOT_REACHABLE", phone: str = "9876543210") -> dict:
    return {
        "ndr_id": f"NDR_{awb}",
        "awb": awb,
        "brand": "Wakefit",
        "reason_code": reason,
        "courier_remark": reason,
        "attempt_no": 1,
        "attempted_at": utc_now().isoformat(),
        "payment_mode": "COD",
        "cod_amount": 599,
        "customer": {"name": "Test", "phone": phone, "preferred_language": "en"},
        "address": {"line1": "10 MG Rd", "city": "Bengaluru", "pincode": "560038"},
        "items": [{"sku": "S1", "name": "Pillow", "qty": 1}],
        "status": "open",
    }


def _shp_payload(awb: str, status: str = "NDR", next_attempt=None, timeline=None, address=None) -> dict:
    return {
        "awb": awb,
        "brand": "Wakefit",
        "status": status,
        "payment_mode": "COD",
        "cod_amount": 599,
        "address": address or {"line1": "10 MG Rd", "city": "Bengaluru", "pincode": "560038"},
        "next_attempt": next_attempt,
        "payment_link": None,
        "opted_out": False,
        "timeline": timeline or [],
    }


@respx.mock
async def test_scenario_d_and_e_duplicate_and_concurrent_confirmations(db_session_factory) -> None:
    awb = "DLVCONC1"
    respx.get("https://tms.example/v1/ndr", params={"awb": awb}).mock(
        return_value=httpx.Response(200, json={"data": [_ndr_payload(awb)], "page": 1, "per_page": 50, "total": 1, "next_page": None})
    )
    respx.get(f"https://tms.example/v1/shipments/{awb}").mock(
        return_value=httpx.Response(200, json=_shp_payload(awb))
    )
    post_route = respx.post(f"https://tms.example/v1/shipments/{awb}/reattempt").mock(
        return_value=httpx.Response(
            200,
            json=_shp_payload(awb, status="REATTEMPT_SCHEDULED", next_attempt={"date": "2026-12-28", "slot": "morning"}),
        )
    )

    async with TmsClient(
        "k", base_url="https://tms.example", rate_limiter=PriorityRateLimiter(rate_per_minute=100)
    ) as client:
        async with db_session_factory() as s0:
            orch0 = ConversationOrchestrator(s0, client, DeterministicNluProvider())
            conv, _ = await orch0.start_eval_conversation(awb)
            await orch0.handle_customer_turn(conv.id, "Deliver tomorrow morning please")

        # Scenario E: two concurrent confirmation requests on the same conversation
        async def send_confirm():
            async with db_session_factory() as s:
                o = ConversationOrchestrator(s, client, DeterministicNluProvider())
                return await o.handle_customer_turn(conv.id, "Yes, correct")

        r1, r2 = await asyncio.gather(send_confirm(), send_confirm())
        # Exactly one writes and replies; the second sees RESOLVED and returns []
        assert post_route.call_count == 1
        assert sorted([len(r1), len(r2)]) == [0, 1]

        # Scenario D: another sequential duplicate confirmation returns [] with 0 extra writes
        async with db_session_factory() as s3:
            o3 = ConversationOrchestrator(s3, client, DeterministicNluProvider())
            r3 = await o3.handle_customer_turn(conv.id, "Yes, correct")
            assert r3 == []
            assert post_route.call_count == 1


@respx.mock
async def test_scenario_f_and_g_outbox_crash_and_local_sync_recovery(db_session_factory) -> None:
    awb_f = "DLVRECF"
    awb_g = "DLVRECG"

    respx.get(f"https://tms.example/v1/shipments/{awb_g}").mock(
        return_value=httpx.Response(
            200,
            json=_shp_payload(
                awb_g,
                status="REATTEMPT_SCHEDULED",
                next_attempt={"date": "2026-12-28", "slot": "evening"},
                timeline=[{"at": "2026-12-27T07:00:00Z", "event": "REATTEMPT_SCHEDULED"}],
            ),
        )
    )

    async with db_session_factory() as session:
        for awb in (awb_f, awb_g):
            session.add(
                Shipment(
                    awb=awb,
                    brand="Wakefit",
                    payment_mode="COD",
                    cod_amount=599,
                    tms_status="NDR",
                    address_line1="10 MG Rd",
                    address_city="Bengaluru",
                    address_pincode="560038",
                    items_json=[],
                )
            )
            session.add(
                NdrEvent(
                    ndr_id=f"NDR_{awb}",
                    awb=awb,
                    reason_code="ADDRESS_ISSUE" if awb == awb_f else "CUSTOMER_NOT_REACHABLE",
                    courier_remark="test",
                    attempt_no=1,
                    attempted_at=utc_now(),
                    tms_ndr_status="open",
                )
            )
        await session.flush()

        # Scenario F: outbox SUCCEEDED, conversation stuck in ACTION_PENDING
        conv_f = Conversation(
            ndr_id=f"NDR_{awb_f}",
            awb=awb_f,
            state=ConversationState.ACTION_PENDING.value,
            detected_language="en",
        )
        session.add(conv_f)
        await session.flush()
        session.add(
            TmsWriteOutbox(
                conversation_id=conv_f.id,
                awb=awb_f,
                ndr_id=f"NDR_{awb_f}",
                action_type="address",
                operation_identity=f"{awb_f}:NDR_{awb_f}:address:abc",
                idempotency_key="11111111-1111-1111-1111-111111111111",
                payload_json={"line1": "Flat 1", "landmark": "ATM", "city": "Bengaluru", "pincode": "560038"},
                status=OutboxStatus.SUCCEEDED.value,
                attempts=1,
            )
        )

        # Scenario G: app restarted while outbox was IN_FLIGHT for reattempt
        conv_g = Conversation(
            ndr_id=f"NDR_{awb_g}",
            awb=awb_g,
            state=ConversationState.ACTION_PENDING.value,
            detected_language="en",
        )
        session.add(conv_g)
        await session.flush()
        session.add(
            TmsWriteOutbox(
                conversation_id=conv_g.id,
                awb=awb_g,
                ndr_id=f"NDR_{awb_g}",
                action_type="reattempt",
                operation_identity=f"{awb_g}:NDR_{awb_g}:reattempt",
                idempotency_key="22222222-2222-2222-2222-222222222222",
                payload_json={"date": "2026-12-28", "slot": "evening", "note": "test"},
                status=OutboxStatus.IN_FLIGHT.value,
                attempts=1,
            )
        )
        await session.commit()

    async with TmsClient(
        "k", base_url="https://tms.example", rate_limiter=PriorityRateLimiter(rate_per_minute=100)
    ) as client:
        async with db_session_factory() as rec_sess:
            count = await OutboxService(rec_sess, client).reconcile_pending_outbox()
            assert count >= 2

        async with db_session_factory() as check_sess:
            cf = (await check_sess.execute(select(Conversation).where(Conversation.awb == awb_f))).scalar_one()
            cg = (await check_sess.execute(select(Conversation).where(Conversation.awb == awb_g))).scalar_one()
            ob_g = (await check_sess.execute(select(TmsWriteOutbox).where(TmsWriteOutbox.awb == awb_g))).scalar_one()
            assert cf.state == ConversationState.RESOLVED.value
            assert cf.resolution_action == "address_update"
            assert ob_g.status == OutboxStatus.SUCCEEDED.value
            assert cg.state == ConversationState.RESOLVED.value
            assert cg.resolution_action == "reattempt"


async def test_scenario_i_open_ndr_after_address_update_not_recontacted(db_session) -> None:
    ev = TmsNdrEvent.model_validate(_ndr_payload("DLVOPENADDR", reason="ADDRESS_ISSUE"))
    svc = NdrIngestionService(db_session)
    r1 = await svc.ingest_event(ev)
    assert r1.should_contact is True

    db_session.add(
        Conversation(
            ndr_id=ev.ndr_id,
            awb=ev.awb,
            state=ConversationState.RESOLVED.value,
            detected_language="en",
            resolution_action="address_update",
        )
    )
    await db_session.commit()

    # TMS still returns status="open" after POST /address -> poller must NOT re-contact
    r2 = await svc.ingest_event(ev)
    assert r2.should_contact is False
    assert r2.skip_reason and r2.skip_reason.startswith("EXISTING_CONVERSATION")


async def test_gemini_malformed_json_fallback_and_pii_redaction() -> None:
    ctx = NluContext(
        customer_text="My number is 9876543210 and I am confused about delivery",
        conversation_state="AWAITING_CUSTOMER",
        reason_code="CUSTOMER_NOT_REACHABLE",
        preferred_language="en",
    )
    fake_settings = Settings(llm_provider="gemini", gemini_api_key="fake-gemini-key")

    captured_prompts: list[str] = []

    async def fake_generate_content(**kwargs):
        captured_prompts.append(kwargs["contents"])
        return SimpleNamespace(text="{not valid json", usage_metadata=None)

    fake_client = MagicMock()
    fake_client.aio.models.generate_content = AsyncMock(side_effect=fake_generate_content)

    with patch("app.agents.provider.get_settings", return_value=fake_settings), patch(
        "google.genai.Client", return_value=fake_client
    ):
        provider = GeminiNluProvider()
        res = await provider.analyze_turn(ctx)

    # Phone number must be scrubbed before leaving to Gemini, and malformed JSON falls back safely
    assert captured_prompts
    assert "9876543210" not in captured_prompts[0]
    assert "[PHONE_REDACTED]" in captured_prompts[0]
    assert res.intent == "unknown"


async def test_security_ops_auth_readyz_and_production_guardrails(tmp_path) -> None:
    # 1. Production config rejects unsafe defaults
    with pytest.raises(RuntimeError):
        Settings(app_env="production", eval_endpoints_enabled=True).validate_production_safety()
    with pytest.raises(RuntimeError):
        Settings(app_env="production", eval_endpoints_enabled=False, ops_api_key="").validate_production_safety()
    with pytest.raises(RuntimeError):
        Settings(
            app_env="production",
            eval_endpoints_enabled=False,
            ops_api_key="strong-key",
            pii_hash_salt="dev-only-change-in-production",
        ).validate_production_safety()
    with pytest.raises(RuntimeError):
        Settings(
            app_env="production",
            eval_endpoints_enabled=False,
            ops_api_key="strong-key",
            pii_hash_salt="custom-random-salt-123",
            cors_origins="*",
        ).validate_production_safety()

    # 2. Ops API key enforcement & /readyz
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'sec_test.db'}"
    engine, _ = create_engine_and_sessionmaker(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()

    prod_like = Settings(
        _env_file=None,
        app_env="production",
        eval_endpoints_enabled=False,
        ndr_poller_enabled=False,
        reminder_worker_enabled=False,
        outbox_worker_enabled=False,
        tms_gateway_mode="python",
        database_url=db_url,
        ops_api_key="super-secret-ops-key",
        pii_hash_salt="prod-salt-999",
        cors_origins="https://ops.dellivery.example",
    )
    app = create_app(custom_settings=prod_like)

    # Also verify Rust gateway mode in production enforces GATEWAY_SHARED_SECRET
    with pytest.raises(RuntimeError):
        Settings(
            _env_file=None,
            app_env="production",
            eval_endpoints_enabled=False,
            tms_gateway_mode="rust",
            tms_gateway_url="http://tms-gateway:8080",
            gateway_shared_secret="",
            database_url=db_url,
            ops_api_key="super-secret-ops-key",
            pii_hash_salt="prod-salt-999",
            cors_origins="https://ops.dellivery.example",
        ).validate_production_safety()
    with TestClient(app) as client:
        assert client.get("/api/ops/metrics").status_code == 401
        assert client.get("/api/ops/metrics", headers={"X-Ops-Key": "wrong"}).status_code == 401
        assert client.get("/api/ops/metrics", headers={"X-Ops-Key": "super-secret-ops-key"}).status_code == 200
        assert client.post("/api/eval/conversations", json={"awb": "X", "tms_api_key": "Y"}).status_code == 404
        assert client.get("/healthz").status_code == 200


def test_api_keys_redacted_in_logs() -> None:
    fmt = PiiRedactingFormatter()
    rec = logging.LogRecord("audit", logging.INFO, __file__, 1, "Request", (), None)
    rec.extra_fields = {
        "tms_api_key": "tms_secret_123",
        "gemini_api_key": "AIzaSecret",
        "authorization": "Bearer secret",
    }
    out = json.loads(fmt.format(rec))
    assert "tms_secret_123" not in json.dumps(out)
    assert "AIzaSecret" not in json.dumps(out)
    assert out["context"]["tms_api_key"] == "[REDACTED]"
    assert out["context"]["gemini_api_key"] == "[REDACTED]"
