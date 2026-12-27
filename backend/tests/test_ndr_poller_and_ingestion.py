import httpx
import respx
from sqlalchemy import func, select

from app.integrations.tms_client import PriorityRateLimiter, TmsClient
from app.models import Conversation, ConversationState, NdrEvent, OptOut, Shipment
from app.schemas.tms import TmsNdrEvent
from app.services.ndr_ingestion import NdrIngestionService
from app.workers.ndr_poller import NdrPoller


def _sample_ndr_payload(ndr_id: str, awb: str, phone: str = "9876543210") -> dict:
    return {
        "ndr_id": ndr_id,
        "awb": awb,
        "brand": "Wakefit",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "courier_remark": "Phone switched off",
        "attempt_no": 1,
        "attempted_at": "2026-12-27T06:00:00Z",
        "payment_mode": "COD",
        "cod_amount": 599,
        "customer": {"name": "Asha", "phone": phone, "preferred_language": "en"},
        "address": {"line1": "101 Main Rd", "city": "Mumbai", "pincode": "400013"},
        "items": [{"sku": "SKU1", "name": "Pillow", "qty": 1}],
        "status": "open",
    }


@respx.mock
async def test_poller_pagination_dedup_and_cursor_recovery(db_session_factory) -> None:
    page1 = {
        "data": [_sample_ndr_payload("NDR1", "DLV1")],
        "page": 1,
        "per_page": 1,
        "total": 2,
        "next_page": 2,
    }
    page2 = {
        "data": [_sample_ndr_payload("NDR2", "DLV2")],
        "page": 2,
        "per_page": 1,
        "total": 2,
        "next_page": None,
    }

    route = respx.get("https://tms.example/v1/ndr").mock(
        side_effect=[
            httpx.Response(200, json=page1),
            httpx.Response(500, json={"error": {"code": "ERR", "message": "flaky"}}),
            httpx.Response(200, json=page2),
        ]
    )

    async def no_sleep(_: float) -> None:
        return None

    async with TmsClient(
        "test-key",
        base_url="https://tms.example",
        rate_limiter=PriorityRateLimiter(rate_per_minute=100),
        max_retries=1,
        sleeper=no_sleep,
    ) as client:
        poller = NdrPoller(db_session_factory, client, per_page=1)

        # Cycle 1 succeeds page 1, fails page 2 -> preserves resume cursor at page 2
        stats1 = await poller.poll_once()
        assert stats1.pages_fetched == 1
        assert stats1.new_events == 1

        # Cycle 2 resumes from page 2 without re-fetching page 1
        stats2 = await poller.poll_once()
        assert stats2.pages_fetched == 1
        assert stats2.last_page_completed == 2
        assert stats2.new_events == 1

    assert route.call_count == 3
    async with db_session_factory() as session:
        count = (await session.execute(select(func.count(NdrEvent.ndr_id)))).scalar_one()
        assert count == 2


async def test_ingestion_never_recontacts_opted_out_or_resolved_shipment(db_session) -> None:
    svc = NdrIngestionService(db_session)
    ev1 = TmsNdrEvent.model_validate(_sample_ndr_payload("NDR10", "DLV10"))
    r1 = await svc.ingest_event(ev1)
    assert r1.is_new_ndr is True
    assert r1.should_contact is True

    # Mark conversation resolved and opt-out
    db_session.add(
        Conversation(
            ndr_id="NDR10",
            awb="DLV10",
            state=ConversationState.RESOLVED.value,
            detected_language="en",
        )
    )
    await db_session.commit()

    # Re-ingesting same NDR (or new NDR for same shipment) must NOT re-contact
    r2 = await svc.ingest_event(ev1)
    assert r2.is_new_ndr is False
    assert r2.should_contact is False
    assert r2.skip_reason and r2.skip_reason.startswith("EXISTING_CONVERSATION")

    # Opt-out suppresses even a brand-new shipment with the same phone hash
    shp = await db_session.get(Shipment, "DLV10")
    db_session.add(
        OptOut(awb="DLV10", phone_hash=shp.customer_phone_hash, source="CUSTOMER_STOP", tms_synced=True)
    )
    await db_session.commit()

    ev_new = TmsNdrEvent.model_validate(_sample_ndr_payload("NDR11", "DLV11"))
    r3 = await svc.ingest_event(ev_new)
    assert r3.should_contact is False
    assert r3.skip_reason == "OPTED_OUT"
