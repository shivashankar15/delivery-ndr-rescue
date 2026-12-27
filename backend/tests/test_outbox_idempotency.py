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


@respx.mock
async def test_prewrite_presend_and_rate_limit_defer_without_escalating_while_auth_escalates(
    db_session: AsyncSession,
) -> None:
    from app.integrations.rust_gateway_client import RustGatewayTmsClient

    await _seed_shipment(db_session, "DLV500")
    await _seed_shipment(db_session, "DLV501")
    await _seed_shipment(db_session, "DLV502")
    gw_url = "http://tms-gateway.test:8080"

    # DLV500: pre-write GET suffers ConnectError then 429 RATE_LIMITED (90s), then sees NDR & succeeds
    respx.get(f"{gw_url}/internal/v1/shipments/DLV500").mock(
        side_effect=[
            httpx.ConnectError("Gateway unreachable pre-send"),
            httpx.Response(
                429,
                headers={"Retry-After": "90"},
                json={
                    "error": {
                        "category": "RATE_LIMITED",
                        "code": "RATE_LIMITED",
                        "message": "Cooling down 90s",
                        "upstream_status": 429,
                        "pre_send": True,
                        "retryable": True,
                        "retry_after_seconds": 90,
                    }
                },
            ),
            httpx.Response(
                200,
                json={
                    "awb": "DLV500",
                    "status": "NDR",
                    "payment_mode": "COD",
                    "address": {"line1": "10 MG Road", "city": "Bengaluru", "pincode": "560038"},
                    "next_attempt": None,
                    "opted_out": False,
                    "timeline": [],
                },
            ),
        ]
    )
    post_500 = respx.post(f"{gw_url}/internal/v1/shipments/DLV500/reattempt").mock(
        return_value=httpx.Response(
            200,
            json={
                "awb": "DLV500",
                "status": "REATTEMPT_SCHEDULED",
                "payment_mode": "COD",
                "address": {"line1": "10 MG Road", "city": "Bengaluru", "pincode": "560038"},
                "next_attempt": {"date": "2026-12-28", "slot": "morning"},
                "opted_out": False,
            },
        )
    )

    # DLV501: non-retryable UPSTREAM_AUTH on pre-write GET must escalate immediately
    respx.get(f"{gw_url}/internal/v1/shipments/DLV501").mock(
        return_value=httpx.Response(
            403,
            json={
                "error": {
                    "category": "UPSTREAM_AUTH",
                    "code": "UPSTREAM_AUTH_FAILED",
                    "message": "Invalid tenant key",
                    "upstream_status": 403,
                    "pre_send": False,
                    "retryable": False,
                    "retry_after_seconds": None,
                }
            },
        )
    )

    # DLV502: pre-write GET seeing conflicting reattempt must still block duplicate write
    respx.get(f"{gw_url}/internal/v1/shipments/DLV502").mock(
        return_value=httpx.Response(
            200,
            json={
                "awb": "DLV502",
                "status": "REATTEMPT_SCHEDULED",
                "payment_mode": "COD",
                "address": {"line1": "10 MG Road", "city": "Bengaluru", "pincode": "560038"},
                "next_attempt": {"date": "2026-12-29", "slot": "evening"},
                "opted_out": False,
                "timeline": [],
            },
        )
    )

    async with RustGatewayTmsClient("key-1", gateway_url=gw_url, shared_secret="sec-1") as client:
        svc = OutboxService(db_session, client)

        # 1. Pre-write ConnectError defers as PENDING with attempts == 0
        ob1, s1 = await svc.execute_write(
            awb="DLV500",
            ndr_id="NDR500",
            conversation_id=None,
            action_type="reattempt",
            payload={"date": "2026-12-28", "slot": "morning", "note": "ok"},
        )
        assert s1 is None
        assert ob1.status == OutboxStatus.PENDING.value
        assert ob1.attempts == 0
        assert ob1.next_retry_at is not None
        key1 = ob1.idempotency_key

        # 2. Pre-write 429 RATE_LIMITED keeps same key, preserves attempts == 0, sets Retry-After
        ob2, s2 = await svc.execute_write(
            awb="DLV500",
            ndr_id="NDR500",
            conversation_id=None,
            action_type="reattempt",
            payload={"date": "2026-12-28", "slot": "morning", "note": "ok"},
        )
        assert s2 is None
        assert ob2.status == OutboxStatus.PENDING.value
        assert ob2.attempts == 0
        assert ob2.idempotency_key == key1
        assert ob2.last_http_status == 429
        assert post_500.call_count == 0

        # 3. Third try succeeds cleanly with exact same key and attempts == 1
        ob3, s3 = await svc.execute_write(
            awb="DLV500",
            ndr_id="NDR500",
            conversation_id=None,
            action_type="reattempt",
            payload={"date": "2026-12-28", "slot": "morning", "note": "ok"},
        )
        assert ob3.status == OutboxStatus.SUCCEEDED.value
        assert ob3.idempotency_key == key1
        assert ob3.attempts == 1
        assert s3 is not None and s3.status == "REATTEMPT_SCHEDULED"

        # 4. Non-retryable UPSTREAM_AUTH escalates immediately
        ob_auth, s_auth = await svc.execute_write(
            awb="DLV501",
            ndr_id="NDR501",
            conversation_id=None,
            action_type="reattempt",
            payload={"date": "2026-12-28", "slot": "morning", "note": "ok"},
        )
        assert s_auth is None
        assert ob_auth.status == OutboxStatus.NEEDS_HUMAN_REVIEW.value

        # 5. Conflicting TMS reattempt still prevents duplicate booking
        ob_conf, _ = await svc.execute_write(
            awb="DLV502",
            ndr_id="NDR502",
            conversation_id=None,
            action_type="reattempt",
            payload={"date": "2026-12-28", "slot": "morning", "note": "ok"},
        )
        assert ob_conf.status == OutboxStatus.NEEDS_HUMAN_REVIEW.value


@respx.mock
async def test_repeated_presend_failures_preserve_retry_budget_for_ambiguous_recovery(
    db_session: AsyncSession,
) -> None:
    from app.integrations.rust_gateway_client import RustGatewayTmsClient

    await _seed_shipment(db_session, "DLV600")
    await _seed_shipment(db_session, "DLV601")
    gw_url = "http://tms-gateway.test:8080"

    # DLV600: 3 consecutive pre-send failures on POST /rto MUST NOT consume mutation budget (attempts stays 0),
    # then a genuine 502 AMBIGUOUS_WRITE (attempts=1) -> reconciliation GET returns NDR ->
    # safe 1 same-key retry (attempts=2) succeeds!
    rto_keys: list[str] = []
    attempt_no = 0

    def _rto_handler(req: httpx.Request) -> httpx.Response:
        nonlocal attempt_no
        attempt_no += 1
        rto_keys.append(req.headers["idempotency-key"])
        if attempt_no == 1:
            raise httpx.ConnectError("Gateway offline pre-send")
        if attempt_no == 2:
            return httpx.Response(
                503,
                json={
                    "error": {
                        "category": "STARTUP_QUARANTINE",
                        "code": "STARTUP_QUARANTINE",
                        "message": "Quarantined 20s",
                        "pre_send": True,
                        "retryable": True,
                        "retry_after_seconds": 20,
                    }
                },
            )
        if attempt_no == 3:
            return httpx.Response(
                429,
                headers={"Retry-After": "15"},
                json={
                    "error": {
                        "category": "RATE_LIMITED",
                        "code": "RATE_LIMITED",
                        "message": "Rate limited 15s",
                        "upstream_status": 429,
                        "pre_send": True,
                        "retryable": True,
                        "retry_after_seconds": 15,
                    }
                },
            )
        if attempt_no == 4:
            # First real transmission hits upstream 500 -> AMBIGUOUS_WRITE
            return httpx.Response(
                502,
                json={
                    "error": {
                        "category": "AMBIGUOUS_WRITE",
                        "code": "WRITE_UPSTREAM_5XX",
                        "message": "Upstream 500",
                        "upstream_status": 500,
                        "pre_send": False,
                        "retryable": False,
                    }
                },
            )
        # 5th call (safe same-key retry from _reconcile_ambiguous_write) succeeds!
        return httpx.Response(
            200,
            json={
                "awb": "DLV600",
                "status": "RTO_CONFIRMED",
                "payment_mode": "COD",
                "address": {"line1": "10 MG Road", "city": "Bengaluru", "pincode": "560038"},
                "opted_out": False,
            },
        )

    respx.post(f"{gw_url}/internal/v1/shipments/DLV600/rto").mock(side_effect=_rto_handler)
    get_600 = respx.get(f"{gw_url}/internal/v1/shipments/DLV600").mock(
        return_value=httpx.Response(
            200,
            json={
                "awb": "DLV600",
                "status": "NDR",
                "payment_mode": "COD",
                "address": {"line1": "10 MG Road", "city": "Bengaluru", "pincode": "560038"},
                "opted_out": False,
                "timeline": [],
            },
        )
    )

    # DLV601: exceeding bounded max pre-send deferrals (> 5) escalates cleanly to NEEDS_HUMAN_REVIEW
    respx.post(f"{gw_url}/internal/v1/shipments/DLV601/opt-out").mock(
        side_effect=httpx.ConnectError("Persistent outage")
    )

    async with RustGatewayTmsClient("key-1", gateway_url=gw_url, shared_secret="sec-1") as client:
        svc = OutboxService(db_session, client)

        for expected_status in (None, 503, 429):
            ob, shp = await svc.execute_write(
                awb="DLV600",
                ndr_id="NDR600",
                conversation_id=None,
                action_type="rto",
                payload={"reason": "Refused"},
            )
            assert shp is None
            assert ob.status == OutboxStatus.PENDING.value
            # Critical assertion: pre-send rejections NEVER burned mutation attempt budget!
            assert ob.attempts == 0
            if expected_status is not None:
                assert ob.last_http_status == expected_status

        # 4th execute_write transmits (attempts=1 -> 502 AMBIGUOUS_WRITE -> GET -> NDR -> safe retry -> SUCCEEDED!)
        ob_final, shp_final = await svc.execute_write(
            awb="DLV600",
            ndr_id="NDR600",
            conversation_id=None,
            action_type="rto",
            payload={"reason": "Refused"},
        )
        assert get_600.call_count == 1
        assert ob_final.status == OutboxStatus.SUCCEEDED.value
        assert ob_final.attempts == 2
        assert shp_final is not None and shp_final.status == "RTO_CONFIRMED"
        assert len(set(rto_keys)) == 1 and len(rto_keys) == 5

        # Bounded pre-send deferrals escalate after > 5 pre-send failures
        for i in range(6):
            ob_cap, _ = await svc.execute_write(
                awb="DLV601",
                ndr_id="NDR601",
                conversation_id=None,
                action_type="opt-out",
                payload={},
            )
            if i < 5:
                assert ob_cap.status == OutboxStatus.PENDING.value
            else:
                assert ob_cap.status == OutboxStatus.NEEDS_HUMAN_REVIEW.value


@respx.mock
async def test_prewrite_transient_5xx_defers_safely_and_preserves_budget_while_validation_escalates(
    db_session: AsyncSession,
) -> None:
    from app.integrations.rust_gateway_client import RustGatewayTmsClient
    from app.models import AuditLog

    await _seed_shipment(db_session, "DLV700")
    await _seed_shipment(db_session, "DLV701")
    await _seed_shipment(db_session, "DLV702")
    await _seed_shipment(db_session, "DLV703")
    gw_url = "http://tms-gateway.test:8080"

    # Case A: Pre-write GET returns retryable 502 then 504 TRANSIENT_READ, then 200 NDR -> POST succeeds!
    respx.get(f"{gw_url}/internal/v1/shipments/DLV700").mock(
        side_effect=[
            httpx.Response(
                502,
                json={
                    "error": {
                        "category": "TRANSIENT_READ",
                        "code": "UPSTREAM_5XX",
                        "message": "Upstream 502 on GET",
                        "upstream_status": 502,
                        "pre_send": False,
                        "retryable": True,
                        "retry_after_seconds": None,
                    }
                },
            ),
            httpx.Response(
                504,
                json={
                    "error": {
                        "category": "TRANSIENT_READ",
                        "code": "READ_TIMEOUT",
                        "message": "Upstream 504 on GET",
                        "upstream_status": 504,
                        "pre_send": False,
                        "retryable": True,
                        "retry_after_seconds": None,
                    }
                },
            ),
            httpx.Response(
                200,
                json={
                    "awb": "DLV700",
                    "status": "NDR",
                    "payment_mode": "COD",
                    "address": {"line1": "10 MG Road", "city": "Bengaluru", "pincode": "560038"},
                    "next_attempt": None,
                    "opted_out": False,
                    "timeline": [],
                },
            ),
        ]
    )
    post_700 = respx.post(f"{gw_url}/internal/v1/shipments/DLV700/reattempt").mock(
        return_value=httpx.Response(
            200,
            json={
                "awb": "DLV700",
                "status": "REATTEMPT_SCHEDULED",
                "payment_mode": "COD",
                "address": {"line1": "10 MG Road", "city": "Bengaluru", "pincode": "560038"},
                "next_attempt": {"date": "2026-12-28", "slot": "morning"},
                "opted_out": False,
            },
        )
    )

    # Case C: Non-retryable validation failure on pre-write GET -> escalates immediately
    respx.get(f"{gw_url}/internal/v1/shipments/DLV702").mock(
        return_value=httpx.Response(
            400,
            json={
                "error": {
                    "category": "VALIDATION",
                    "code": "BAD_REQUEST",
                    "message": "Invalid shipment state query",
                    "upstream_status": 400,
                    "pre_send": False,
                    "retryable": False,
                    "retry_after_seconds": None,
                }
            },
        )
    )

    # Case D: Existing conflicting reattempt still escalates & blocks duplicate write
    respx.get(f"{gw_url}/internal/v1/shipments/DLV703").mock(
        return_value=httpx.Response(
            200,
            json={
                "awb": "DLV703",
                "status": "REATTEMPT_SCHEDULED",
                "payment_mode": "COD",
                "address": {"line1": "10 MG Road", "city": "Bengaluru", "pincode": "560038"},
                "next_attempt": {"date": "2026-12-29", "slot": "afternoon"},
                "opted_out": False,
                "timeline": [{"at": "2026-12-27T08:00:00Z", "event": "REATTEMPT_SCHEDULED"}],
            },
        )
    )

    async with RustGatewayTmsClient("key-1", gateway_url=gw_url, shared_secret="sec-1") as client:
        svc = OutboxService(db_session, client)

        # Transient 502 on pre-write GET -> PENDING, attempts == 0, next_retry_at set
        ob1, s1 = await svc.execute_write(
            awb="DLV700",
            ndr_id="NDR700",
            conversation_id=None,
            action_type="reattempt",
            payload={"date": "2026-12-28", "slot": "morning", "note": "ok"},
        )
        assert s1 is None
        assert ob1.status == OutboxStatus.PENDING.value
        assert ob1.attempts == 0
        assert ob1.last_http_status == 502
        assert ob1.next_retry_at is not None
        key_saved = ob1.idempotency_key
        t1 = ob1.next_retry_at

        # Second transient 504 -> still PENDING, exact same idempotency_key, attempts == 0, progressive delay
        ob2, s2 = await svc.execute_write(
            awb="DLV700",
            ndr_id="NDR700",
            conversation_id=None,
            action_type="reattempt",
            payload={"date": "2026-12-28", "slot": "morning", "note": "ok"},
        )
        assert s2 is None
        assert ob2.status == OutboxStatus.PENDING.value
        assert ob2.attempts == 0
        assert ob2.last_http_status == 504
        assert ob2.idempotency_key == key_saved
        assert ob2.next_retry_at is not None and ob2.next_retry_at >= t1
        assert post_700.call_count == 0

        # Third try sees NDR -> sends reattempt with exact same idempotency_key -> SUCCEEDED (attempts == 1)
        ob3, s3 = await svc.execute_write(
            awb="DLV700",
            ndr_id="NDR700",
            conversation_id=None,
            action_type="reattempt",
            payload={"date": "2026-12-28", "slot": "morning", "note": "ok"},
        )
        assert ob3.status == OutboxStatus.SUCCEEDED.value
        assert ob3.attempts == 1
        assert ob3.idempotency_key == key_saved
        assert s3 is not None and s3.status == "REATTEMPT_SCHEDULED"
        assert post_700.call_count == 1
        assert post_700.calls[0].request.headers["idempotency-key"] == key_saved

        logs_700 = (
            await db_session.execute(select(AuditLog).where(AuditLog.entity_id == "DLV700"))
        ).scalars().all()
        assert any(l.event_type == "TMS_PREWRITE_DEFERRED_TRANSIENT" for l in logs_700)

        # Case C: Non-retryable validation failure escalates immediately
        ob_val, s_val = await svc.execute_write(
            awb="DLV702",
            ndr_id="NDR702",
            conversation_id=None,
            action_type="reattempt",
            payload={"date": "2026-12-28", "slot": "morning", "note": "ok"},
        )
        assert s_val is None
        assert ob_val.status == OutboxStatus.NEEDS_HUMAN_REVIEW.value

        # Case D: Conflicting reattempt blocks duplicate write
        ob_dup, _ = await svc.execute_write(
            awb="DLV703",
            ndr_id="NDR703",
            conversation_id=None,
            action_type="reattempt",
            payload={"date": "2026-12-28", "slot": "morning", "note": "ok"},
        )
        assert ob_dup.status == OutboxStatus.NEEDS_HUMAN_REVIEW.value

    # Case B: Python TmsClient retryable 500 on pre-write GET also defers safely instead of escalating!
    respx.get("https://tms.example/v1/shipments/DLV701").mock(
        return_value=httpx.Response(500, json={"error": {"code": "TEMP_ERR", "message": "upstream 500"}})
    )

    async def no_sleep(_: float) -> None:
        return None

    async with TmsClient(
        "test-key",
        base_url="https://tms.example",
        rate_limiter=PriorityRateLimiter(rate_per_minute=100),
        max_retries=1,
        sleeper=no_sleep,
    ) as py_client:
        ob_py, s_py = await OutboxService(db_session, py_client).execute_write(
            awb="DLV701",
            ndr_id="NDR701",
            conversation_id=None,
            action_type="reattempt",
            payload={"date": "2026-12-28", "slot": "morning", "note": "ok"},
        )
        assert s_py is None
        assert ob_py.status == OutboxStatus.PENDING.value
        assert ob_py.attempts == 0
        assert ob_py.last_http_status == 500
