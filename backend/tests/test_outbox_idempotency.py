import httpx
import respx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.tms_client import PriorityRateLimiter, TmsClient
from app.models import OutboxStatus, Shipment, TmsWriteOutbox
from app.services.outbox_service import (
    OutboxService,
    build_operation_identity,
    deterministic_idempotency_key,
)


async def _seed_shipment(session: AsyncSession, awb: str = "DLV100") -> Shipment:
    shp = Shipment(
        awb=awb,
        brand="boAt",
        payment_mode="COD",
        cod_amount=999,
        tms_status="NDR",
        address_line1="10 MG Road",
        address_city="Bengaluru",
        address_pincode="560038",
        items_json=[],
    )
    session.add(shp)
    await session.commit()
    return shp


def test_deterministic_idempotency_key() -> None:
    op1 = build_operation_identity("DLV100", "NDR100", "reattempt", {"date": "2026-12-28", "slot": "morning"})
    op2 = build_operation_identity("DLV100", "NDR100", "reattempt", {"date": "2026-12-29", "slot": "evening"})
    assert op1 == op2
    assert deterministic_idempotency_key(op1) == deterministic_idempotency_key(op2)


@respx.mock
async def test_outbox_prevents_duplicate_reattempt(db_session: AsyncSession) -> None:
    await _seed_shipment(db_session, "DLV100")

    get_route = respx.get("https://tms.example/v1/shipments/DLV100").mock(
        return_value=httpx.Response(
            200,
            json={
                "awb": "DLV100",
                "status": "NDR",
                "payment_mode": "COD",
                "address": {"line1": "10 MG Road", "city": "Bengaluru", "pincode": "560038"},
                "next_attempt": None,
                "opted_out": False,
                "timeline": [],
            },
        )
    )
    post_route = respx.post("https://tms.example/v1/shipments/DLV100/reattempt").mock(
        return_value=httpx.Response(
            200,
            json={
                "awb": "DLV100",
                "status": "REATTEMPT_SCHEDULED",
                "payment_mode": "COD",
                "address": {"line1": "10 MG Road", "city": "Bengaluru", "pincode": "560038"},
                "next_attempt": {"date": "2026-12-28", "slot": "morning"},
                "opted_out": False,
            },
        )
    )

    async with TmsClient(
        "test-key",
        base_url="https://tms.example",
        rate_limiter=PriorityRateLimiter(rate_per_minute=100),
    ) as client:
        outbox_svc = OutboxService(db_session, client)
        ob1, shp1 = await outbox_svc.execute_write(
            awb="DLV100",
            ndr_id="NDR100",
            conversation_id=None,
            action_type="reattempt",
            payload={"date": "2026-12-28", "slot": "morning", "note": "ok"},
        )
        # Second attempt (even with different NDR ID or same NDR ID) must NOT call POST again
        ob2, _ = await outbox_svc.execute_write(
            awb="DLV100",
            ndr_id="NDR100",
            conversation_id=None,
            action_type="reattempt",
            payload={"date": "2026-12-28", "slot": "morning", "note": "ok"},
        )
        ob3, _ = await outbox_svc.execute_write(
            awb="DLV100",
            ndr_id="NDR100_ALT",
            conversation_id=None,
            action_type="reattempt",
            payload={"date": "2026-12-29", "slot": "afternoon", "note": "dup"},
        )

    assert ob1.status == OutboxStatus.SUCCEEDED.value
    assert ob2.id == ob1.id
    assert ob3.status == OutboxStatus.NEEDS_HUMAN_REVIEW.value
    assert shp1 is not None and shp1.status == "REATTEMPT_SCHEDULED"
    assert post_route.call_count == 1
    assert get_route.call_count == 1


@respx.mock
async def test_lost_write_response_reconciles_succeeded(db_session: AsyncSession) -> None:
    await _seed_shipment(db_session, "DLV200")

    # Pre-write GET returns NDR, POST times out (write actually succeeded on TMS),
    # Reconciliation GET returns REATTEMPT_SCHEDULED matching payload!
    respx.get("https://tms.example/v1/shipments/DLV200").mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "awb": "DLV200",
                    "status": "NDR",
                    "payment_mode": "COD",
                    "address": {"line1": "10 MG Road", "city": "Bengaluru", "pincode": "560038"},
                    "next_attempt": None,
                    "opted_out": False,
                    "timeline": [],
                },
            ),
            httpx.Response(
                200,
                json={
                    "awb": "DLV200",
                    "status": "REATTEMPT_SCHEDULED",
                    "payment_mode": "COD",
                    "address": {"line1": "10 MG Road", "city": "Bengaluru", "pincode": "560038"},
                    "next_attempt": {"date": "2026-12-28", "slot": "evening"},
                    "opted_out": False,
                    "timeline": [{"at": "2026-12-27T07:00:00Z", "event": "REATTEMPT_SCHEDULED"}],
                },
            ),
        ]
    )
    post_route = respx.post("https://tms.example/v1/shipments/DLV200/reattempt").mock(
        side_effect=httpx.ReadTimeout("lost response")
    )

    async with TmsClient(
        "test-key",
        base_url="https://tms.example",
        rate_limiter=PriorityRateLimiter(rate_per_minute=100),
    ) as client:
        outbox, shp = await OutboxService(db_session, client).execute_write(
            awb="DLV200",
            ndr_id="NDR200",
            conversation_id=None,
            action_type="reattempt",
            payload={"date": "2026-12-28", "slot": "evening", "note": "ok"},
        )

    assert post_route.call_count == 1
    assert outbox.status == OutboxStatus.SUCCEEDED.value
    assert shp is not None and shp.status == "REATTEMPT_SCHEDULED"


@respx.mock
async def test_lost_write_reconciles_and_retries_same_idempotency_key_when_safe(
    db_session: AsyncSession,
) -> None:
    await _seed_shipment(db_session, "DLV300")

    # Pre-write GET -> NDR, POST -> ReadTimeout, Reconciliation GET -> still NDR,
    # Safe retry POST -> 200 OK using the EXACT SAME Idempotency-Key!
    respx.get("https://tms.example/v1/shipments/DLV300").mock(
        return_value=httpx.Response(
            200,
            json={
                "awb": "DLV300",
                "status": "NDR",
                "payment_mode": "COD",
                "address": {"line1": "10 MG Road", "city": "Bengaluru", "pincode": "560038"},
                "next_attempt": None,
                "opted_out": False,
                "timeline": [],
            },
        )
    )
    seen_keys: list[str] = []

    def post_handler(request: httpx.Request) -> httpx.Response:
        seen_keys.append(request.headers["Idempotency-Key"])
        if len(seen_keys) == 1:
            raise httpx.ReadTimeout("first attempt dropped")
        return httpx.Response(
            200,
            json={
                "awb": "DLV300",
                "status": "REATTEMPT_SCHEDULED",
                "payment_mode": "COD",
                "address": {"line1": "10 MG Road", "city": "Bengaluru", "pincode": "560038"},
                "next_attempt": {"date": "2026-12-28", "slot": "morning"},
                "opted_out": False,
            },
        )

    respx.post("https://tms.example/v1/shipments/DLV300/reattempt").mock(side_effect=post_handler)

    async with TmsClient(
        "test-key",
        base_url="https://tms.example",
        rate_limiter=PriorityRateLimiter(rate_per_minute=100),
    ) as client:
        outbox, shp = await OutboxService(db_session, client).execute_write(
            awb="DLV300",
            ndr_id="NDR300",
            conversation_id=None,
            action_type="reattempt",
            payload={"date": "2026-12-28", "slot": "morning", "note": "ok"},
        )

    assert len(seen_keys) == 2
    assert seen_keys[0] == seen_keys[1]
    assert outbox.status == OutboxStatus.SUCCEEDED.value
    assert shp is not None and shp.status == "REATTEMPT_SCHEDULED"


@respx.mock
async def test_unresolved_ambiguous_write_flags_human_review(db_session: AsyncSession) -> None:
    await _seed_shipment(db_session, "DLV400")

    respx.get("https://tms.example/v1/shipments/DLV400").mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "awb": "DLV400",
                    "status": "NDR",
                    "payment_mode": "COD",
                    "address": {"line1": "10 MG Road", "city": "Bengaluru", "pincode": "560038"},
                    "next_attempt": None,
                    "opted_out": False,
                    "timeline": [],
                },
            ),
            httpx.Response(500, json={"error": {"code": "DOWN", "message": "still down"}}),
        ]
    )
    respx.post("https://tms.example/v1/shipments/DLV400/reattempt").mock(
        side_effect=httpx.ReadTimeout("dropped")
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
        outbox, shp = await OutboxService(db_session, client).execute_write(
            awb="DLV400",
            ndr_id="NDR400",
            conversation_id=None,
            action_type="reattempt",
            payload={"date": "2026-12-28", "slot": "morning", "note": "ok"},
        )

    assert shp is None
    assert outbox.status == OutboxStatus.NEEDS_HUMAN_REVIEW.value
    saved = (
        await db_session.execute(select(TmsWriteOutbox).where(TmsWriteOutbox.awb == "DLV400"))
    ).scalar_one()
    assert saved.status == OutboxStatus.NEEDS_HUMAN_REVIEW.value
