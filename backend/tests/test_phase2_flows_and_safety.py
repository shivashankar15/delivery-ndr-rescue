import httpx
import respx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.orchestrator import ConversationOrchestrator
from app.agents.policy import reply_violates_no_promise_policy
from app.agents.provider import DeterministicNluProvider
from app.core.time import utc_now
from app.integrations.tms_client import PriorityRateLimiter, TmsClient
from app.models import Conversation, ConversationState, Message


def _mock_ndr(
    awb: str,
    reason_code: str,
    lang: str | None = "en",
    city: str = "Bengaluru",
    phone: str | None = None,
) -> dict:
    return {
        "data": [
            {
                "ndr_id": f"NDR_{awb}",
                "awb": awb,
                "brand": "Bewakoof",
                "reason_code": reason_code,
                "courier_remark": reason_code,
                "attempt_no": 1,
                "attempted_at": utc_now().isoformat(),
                "payment_mode": "COD",
                "cod_amount": 699,
                "customer": {
                    "name": "Test User",
                    "phone": phone or f"9{abs(hash(awb)) % 1000000000:09d}",
                    "preferred_language": lang,
                },
                "address": {"line1": "12 Old Rd", "city": city, "pincode": "560038"},
                "items": [{"sku": "S1", "name": "Tee", "qty": 1}],
                "status": "open",
            }
        ],
        "page": 1,
        "per_page": 50,
        "total": 1,
        "next_page": None,
    }


def _mock_shipment(awb: str, status: str = "NDR", payment_mode: str = "COD", payment_link: str | None = None, next_attempt: dict | None = None) -> dict:
    return {
        "awb": awb,
        "brand": "Bewakoof",
        "status": status,
        "payment_mode": payment_mode,
        "cod_amount": 699,
        "address": {"line1": "12 Old Rd", "city": "Bengaluru", "pincode": "560038"},
        "next_attempt": next_attempt,
        "payment_link": payment_link,
        "opted_out": False,
        "timeline": [],
    }


@respx.mock
async def test_sunday_and_invalid_date_rejection_then_reattempt(db_session: AsyncSession) -> None:
    awb = "DLVSUN1"
    respx.get("https://tms.example/v1/ndr", params={"awb": awb}).mock(
        return_value=httpx.Response(200, json=_mock_ndr(awb, "CUSTOMER_NOT_REACHABLE", "en"))
    )
    respx.get(f"https://tms.example/v1/shipments/{awb}").mock(
        return_value=httpx.Response(200, json=_mock_shipment(awb))
    )
    reattempt_post = respx.post(f"https://tms.example/v1/shipments/{awb}/reattempt").mock(
        return_value=httpx.Response(
            200,
            json=_mock_shipment(
                awb,
                status="REATTEMPT_SCHEDULED",
                next_attempt={"date": "2026-12-28", "slot": "morning"},
            ),
        )
    )

    async with TmsClient(
        "k", base_url="https://tms.example", rate_limiter=PriorityRateLimiter(rate_per_minute=100)
    ) as client:
        orch = ConversationOrchestrator(db_session, client, DeterministicNluProvider())
        conv, _ = await orch.start_eval_conversation(awb)

        # Sunday must be rejected
        r_sun = await orch.handle_customer_turn(conv.id, "Please deliver on Sunday morning")
        assert "sunday" in r_sun[0].lower()
        assert reattempt_post.call_count == 0

        # Out-of-window date (>3 days) must be rejected
        r_far = await orch.handle_customer_turn(conv.id, "Deliver in 6 days evening")
        assert "3 days" in r_far[0].lower()
        assert reattempt_post.call_count == 0

        # Valid date without slot enters COLLECTING_SLOT
        r_date = await orch.handle_customer_turn(conv.id, "Deliver tomorrow please")
        assert "morning, afternoon, or evening" in r_date[0].lower()
        refreshed = await db_session.get(Conversation, conv.id)
        assert refreshed.state == ConversationState.COLLECTING_SLOT.value

        # Provide slot -> AWAITING_FINAL_CONFIRMATION
        r_slot = await orch.handle_customer_turn(conv.id, "morning")
        assert "confirm" in r_slot[0].lower()
        assert reattempt_post.call_count == 0

        # Explicit confirmation triggers TMS write
        r_ok = await orch.handle_customer_turn(conv.id, "Yes, correct")
        assert "scheduled" in r_ok[0].lower()
        assert reattempt_post.call_count == 1
        assert (await db_session.get(Conversation, conv.id)).state == ConversationState.RESOLVED.value


@respx.mock
async def test_address_missing_landmark_and_unserviceable_pincode(db_session: AsyncSession) -> None:
    awb = "DLVADDR2"
    respx.get("https://tms.example/v1/ndr", params={"awb": awb}).mock(
        return_value=httpx.Response(200, json=_mock_ndr(awb, "ADDRESS_ISSUE", "en"))
    )
    respx.get("https://tms.example/v1/pincodes/999999").mock(
        return_value=httpx.Response(200, json={"pincode": "999999", "valid": True, "serviceable": False})
    )
    respx.get("https://tms.example/v1/pincodes/41102").mock(
        return_value=httpx.Response(200, json={"pincode": "41102", "valid": False, "serviceable": False})
    )
    respx.get("https://tms.example/v1/pincodes/560038").mock(
        return_value=httpx.Response(200, json={"pincode": "560038", "valid": True, "serviceable": True})
    )
    addr_post = respx.post(f"https://tms.example/v1/shipments/{awb}/address").mock(
        return_value=httpx.Response(200, json=_mock_shipment(awb))
    )

    async with TmsClient(
        "k", base_url="https://tms.example", rate_limiter=PriorityRateLimiter(rate_per_minute=100)
    ) as client:
        orch = ConversationOrchestrator(db_session, client, DeterministicNluProvider())
        conv, _ = await orch.start_eval_conversation(awb)

        # Missing landmark + unserviceable 6-digit pincode -> distinguishes unserviceable
        r1 = await orch.handle_customer_turn(conv.id, "Flat 10, Green Park, pincode 999999")
        assert "not serviceable" in r1[0].lower()

        # Invalid 5-digit pincode -> distinguishes invalid
        r2 = await orch.handle_customer_turn(conv.id, "41102")
        assert "invalid" in r2[0].lower()

        # Valid pincode, still missing landmark -> COLLECTING_LANDMARK
        r3 = await orch.handle_customer_turn(conv.id, "560038")
        assert "landmark" in r3[0].lower()
        assert (await db_session.get(Conversation, conv.id)).state == ConversationState.COLLECTING_LANDMARK.value

        # Provide landmark -> AWAITING_FINAL_CONFIRMATION
        r4 = await orch.handle_customer_turn(conv.id, "Near Apollo Pharmacy")
        assert "confirm" in r4[0].lower()
        assert addr_post.call_count == 0

        # Confirm -> writes address
        await orch.handle_customer_turn(conv.id, "Yes, correct")
        assert addr_post.call_count == 1
        assert (await db_session.get(Conversation, conv.id)).state == ConversationState.RESOLVED.value


@respx.mock
async def test_multilingual_roman_hindi_and_roman_tamil_and_hi_ta(db_session: AsyncSession) -> None:
    # Roman Tamil reattempt
    awb_rt = "DLVRT1"
    respx.get("https://tms.example/v1/ndr", params={"awb": awb_rt}).mock(
        return_value=httpx.Response(200, json=_mock_ndr(awb_rt, "FUTURE_DELIVERY_REQUESTED", None))
    )
    respx.get(f"https://tms.example/v1/shipments/{awb_rt}").mock(
        return_value=httpx.Response(200, json=_mock_shipment(awb_rt))
    )
    rt_post = respx.post(f"https://tms.example/v1/shipments/{awb_rt}/reattempt").mock(
        return_value=httpx.Response(
            200,
            json=_mock_shipment(awb_rt, status="REATTEMPT_SCHEDULED", next_attempt={"date": "2026-12-28", "slot": "morning"}),
        )
    )

    # Roman Hindi (Hinglish) prepaid
    awb_rh = "DLVRH1"
    respx.get("https://tms.example/v1/ndr", params={"awb": awb_rh}).mock(
        return_value=httpx.Response(200, json=_mock_ndr(awb_rh, "COD_NOT_READY", None))
    )
    rh_post = respx.post(f"https://tms.example/v1/shipments/{awb_rh}/payment-mode").mock(
        return_value=httpx.Response(
            200,
            json=_mock_shipment(awb_rh, payment_mode="PREPAID_PENDING", payment_link="https://pay.dellivery.example/DLVRH1"),
        )
    )

    # Native Hindi & Tamil explicit RTO
    awb_hi = "DLVHI1"
    respx.get("https://tms.example/v1/ndr", params={"awb": awb_hi}).mock(
        return_value=httpx.Response(200, json=_mock_ndr(awb_hi, "CUSTOMER_REFUSED", "hi"))
    )
    hi_post = respx.post(f"https://tms.example/v1/shipments/{awb_hi}/rto").mock(
        return_value=httpx.Response(200, json=_mock_shipment(awb_hi, status="RTO_CONFIRMED"))
    )

    async with TmsClient(
        "k", base_url="https://tms.example", rate_limiter=PriorityRateLimiter(rate_per_minute=100)
    ) as client:
        orch = ConversationOrchestrator(db_session, client, DeterministicNluProvider())

        # Roman Tamil
        c_rt, _ = await orch.start_eval_conversation(awb_rt)
        await orch.handle_customer_turn(c_rt.id, "naalai kaalai vaanga")
        assert (await db_session.get(Conversation, c_rt.id)).detected_language == "ta"
        await orch.handle_customer_turn(c_rt.id, "aam sari")
        assert rt_post.call_count == 1

        # Roman Hindi prepaid -> never claims payment completed before link
        c_rh, _ = await orch.start_eval_conversation(awb_rh)
        r_pre = await orch.handle_customer_turn(c_rh.id, "UPI link bhej do, abhi pay karta hoon")
        assert (await db_session.get(Conversation, c_rh.id)).detected_language == "hinglish"
        assert "https://" not in r_pre[0]  # Not generated until confirmation
        r_pre_done = await orch.handle_customer_turn(c_rh.id, "Haan sahi hai")
        assert "https://pay.dellivery.example/DLVRH1" in r_pre_done[0]
        assert rh_post.call_count == 1

        # Hindi RTO
        c_hi, _ = await orch.start_eval_conversation(awb_hi)
        await orch.handle_customer_turn(c_hi.id, "मैंने यह ऑर्डर नहीं किया। रद्द कीजिए।")
        assert hi_post.call_count == 0
        await orch.handle_customer_turn(c_hi.id, "हाँ, सही है")
        assert hi_post.call_count == 1


@respx.mock
async def test_safety_controls_and_human_takeover(db_session: AsyncSession) -> None:
    awb = "DLVSAFE1"
    respx.get("https://tms.example/v1/ndr", params={"awb": awb}).mock(
        return_value=httpx.Response(200, json=_mock_ndr(awb, "CUSTOMER_REFUSED", "en"))
    )
    opt_post = respx.post(f"https://tms.example/v1/shipments/{awb}/opt-out").mock(
        return_value=httpx.Response(200, json=_mock_shipment(awb))
    )

    # Second conversation for human takeover
    awb_ht = "DLVHT1"
    respx.get("https://tms.example/v1/ndr", params={"awb": awb_ht}).mock(
        return_value=httpx.Response(200, json=_mock_ndr(awb_ht, "CUSTOMER_NOT_REACHABLE", "en"))
    )

    async with TmsClient(
        "k", base_url="https://tms.example", rate_limiter=PriorityRateLimiter(rate_per_minute=100)
    ) as client:
        orch = ConversationOrchestrator(db_session, client, DeterministicNluProvider())
        conv, _ = await orch.start_eval_conversation(awb)

        # Refund/discount demand -> no promise made
        r_disc = await orch.handle_customer_turn(conv.id, "Give me 20% discount and free delivery")
        assert not reply_violates_no_promise_policy(r_disc[0])
        assert "cannot authorize" in r_disc[0].lower()

        # STOP variant in Hinglish
        r_stop = await orch.handle_customer_turn(conv.id, "stop bhejna band karo")
        assert len(r_stop) == 1
        assert opt_post.call_count == 1
        assert (await db_session.get(Conversation, conv.id)).state == ConversationState.OPTED_OUT.value

        # Subsequent message gets nothing
        assert await orch.handle_customer_turn(conv.id, "deliver tomorrow morning") == []

        # Human takeover stops AI replies while saving incoming customer message
        conv_ht, _ = await orch.start_eval_conversation(awb_ht)
        conv_ht.human_takeover = True
        conv_ht.assigned_operator = "fatima@dellivery.in"
        await db_session.commit()

        ht_replies = await orch.handle_customer_turn(conv_ht.id, "Hello, is anyone there?")
        assert ht_replies == []
        msgs = (
            await db_session.execute(
                select(Message).where(Message.conversation_id == conv_ht.id, Message.sender == "CUSTOMER")
            )
        ).scalars().all()
        assert len(msgs) == 1
