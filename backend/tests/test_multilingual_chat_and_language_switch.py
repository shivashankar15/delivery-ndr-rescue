import json
import re
import sys
import types as py_types
import uuid
from datetime import timedelta

import httpx
import respx
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.language import detect_language_switch_request, reply_matches_language_script
from app.agents.orchestrator import ConversationOrchestrator
from app.agents.provider import DeterministicNluProvider, GeminiNluProvider, NluContext
from app.core.config import Settings
from app.core.time import ist_today, utc_now
from app.db.base import Base
from app.db.session import create_engine_and_sessionmaker
from app.integrations.tms_client import PriorityRateLimiter, TmsClient
from app.main import create_app
from app.models import Conversation, ConversationState, Message

_KANNADA_CHAR_RE = re.compile(r"[\u0C80-\u0CFF]")
_TAMIL_CHAR_RE = re.compile(r"[\u0B80-\u0BFF]")
_DEVANAGARI_CHAR_RE = re.compile(r"[\u0900-\u097F]")


def _mock_ndr(
    awb: str,
    reason_code: str,
    lang: str | None = "en",
    brand: str = "Bewakoof",
    city: str = "Bengaluru",
) -> dict:
    return {
        "data": [
            {
                "ndr_id": f"NDR_{awb}",
                "awb": awb,
                "brand": brand,
                "reason_code": reason_code,
                "courier_remark": reason_code,
                "attempt_no": 1,
                "attempted_at": utc_now().isoformat(),
                "payment_mode": "COD",
                "cod_amount": 749,
                "customer": {
                    "name": "Test Customer",
                    "phone": "9876543210",
                    "preferred_language": lang,
                },
                "address": {"line1": "12 MG Rd", "city": city, "pincode": "560038"},
                "items": [{"sku": "S1", "name": "Tee", "qty": 1}],
                "status": "open",
            }
        ],
        "page": 1,
        "per_page": 50,
        "total": 1,
        "next_page": None,
    }


def _mock_shipment(
    awb: str,
    *,
    status: str = "NDR",
    payment_mode: str = "COD",
    payment_link: str | None = None,
    next_attempt: dict | None = None,
    address: dict | None = None,
) -> dict:
    return {
        "awb": awb,
        "brand": "Bewakoof",
        "status": status,
        "payment_mode": payment_mode,
        "cod_amount": 749,
        "address": address or {"line1": "12 MG Rd", "city": "Bengaluru", "pincode": "560038"},
        "next_attempt": next_attempt,
        "payment_link": payment_link,
        "opted_out": False,
        "timeline": [],
    }


def _next_non_sunday_date_and_offset() -> tuple[str, int]:
    today = ist_today()
    for offset in (1, 2, 3):
        cand = today + timedelta(days=offset)
        if cand.weekday() != 6:
            return cand.isoformat(), offset
    return (today + timedelta(days=1)).isoformat(), 1


@respx.mock
async def test_reproduction_tamil_to_kannada_explicit_switch_persists_and_continues(
    tmp_path,
) -> None:
    """
    Exact reproduction case:
    Initial conversation language: Tamil.
    Customer message: "Please continue this conversation in Kannada."
    Verifies explicit switch detection, persisted language in DB & API, Kannada
    acknowledgment + continuation of existing NDR context & pending question,
    and Kannada consistency across all subsequent turns including TMS confirmation.
    """
    db_file = tmp_path / "repro_ta_to_kn.db"
    db_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    engine, session_factory = create_engine_and_sessionmaker(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()

    awb = "DLVREPROKN1"
    target_date, offset = _next_non_sunday_date_and_offset()
    day_word = "tomorrow" if offset == 1 else "day after tomorrow"

    respx.get("https://tms.example/v1/ndr", params={"awb": awb}).mock(
        return_value=httpx.Response(
            200, json=_mock_ndr(awb, "CUSTOMER_NOT_REACHABLE", lang="ta", brand="Wakefit")
        )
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
                next_attempt={"date": target_date, "slot": "morning"},
            ),
        )
    )

    settings = Settings(
        _env_file=None,
        app_env="test",
        eval_endpoints_enabled=False,
        ndr_poller_enabled=False,
        reminder_worker_enabled=False,
        outbox_worker_enabled=False,
        tms_gateway_mode="python",
        tms_base_url="https://tms.example",
        tms_api_key="test-tms-key",
        database_url=db_url,
        llm_provider="fallback",
    )
    app = create_app(custom_settings=settings)

    with TestClient(app) as client:
        # 1. Start in Tamil
        r_start = client.post("/api/chat/start", json={"awb": awb})
        assert r_start.status_code == 200
        start_body = r_start.json()
        cid = start_body["conversation_id"]
        assert start_body["detected_language"] == "ta"
        assert _TAMIL_CHAR_RE.search(start_body["messages"][0]["content"])

        # 2. Exact reproduction message: "Please continue this conversation in Kannada."
        r_switch = client.post(
            f"/api/chat/{cid}/messages",
            json={"text": "Please continue this conversation in Kannada."},
        )
        assert r_switch.status_code == 200
        switch_body = r_switch.json()
        assert switch_body["detected_language"] == "kn"
        assert switch_body["state"] == ConversationState.AWAITING_CUSTOMER.value
        assert len(switch_body["replies"]) == 1
        switch_reply = switch_body["replies"][0]["content"]
        assert switch_body["replies"][0]["language"] == "kn"
        assert _KANNADA_CHAR_RE.search(switch_reply)
        assert not _TAMIL_CHAR_RE.search(switch_reply)
        # Retains shipment & NDR context in Kannada
        assert "Wakefit" in switch_reply
        assert awb in switch_reply

        # Verify persisted preference in GET /api/chat/{id}
        r_get = client.get(f"/api/chat/{cid}")
        assert r_get.status_code == 200
        assert r_get.json()["detected_language"] == "kn"

        # 3. Greeting "hi" responds naturally in Kannada without repeating previous message verbatim
        r_hi = client.post(f"/api/chat/{cid}/messages", json={"text": "hi"})
        assert r_hi.status_code == 200
        hi_body = r_hi.json()
        assert hi_body["detected_language"] == "kn"
        hi_reply = hi_body["replies"][0]["content"]
        assert _KANNADA_CHAR_RE.search(hi_reply)
        assert not _TAMIL_CHAR_RE.search(hi_reply)
        assert hi_reply != switch_reply

        # 4. Partial reattempt date in English words stays in Kannada and asks for slot
        r_date = client.post(f"/api/chat/{cid}/messages", json={"text": day_word})
        assert r_date.status_code == 200
        date_body = r_date.json()
        assert date_body["detected_language"] == "kn"
        assert date_body["state"] == ConversationState.COLLECTING_SLOT.value
        assert _KANNADA_CHAR_RE.search(date_body["replies"][0]["content"])
        assert target_date in date_body["replies"][0]["content"]

        # 5. Another "hi" during COLLECTING_SLOT preserves COLLECTING_SLOT & asks in Kannada
        r_hi2 = client.post(f"/api/chat/{cid}/messages", json={"text": "hi"})
        assert r_hi2.status_code == 200
        hi2_body = r_hi2.json()
        assert hi2_body["detected_language"] == "kn"
        assert hi2_body["state"] == ConversationState.COLLECTING_SLOT.value
        assert _KANNADA_CHAR_RE.search(hi2_body["replies"][0]["content"])
        assert target_date in hi2_body["replies"][0]["content"]

        # 6. Provide slot -> confirmation prompt in Kannada, no TMS write yet
        r_slot = client.post(f"/api/chat/{cid}/messages", json={"text": "morning"})
        assert r_slot.status_code == 200
        slot_body = r_slot.json()
        assert slot_body["detected_language"] == "kn"
        assert slot_body["state"] == ConversationState.AWAITING_FINAL_CONFIRMATION.value
        assert _KANNADA_CHAR_RE.search(slot_body["replies"][0]["content"])
        assert reattempt_post.call_count == 0

        # 7. Confirm in English ("Yes") -> still replies in Kannada & executes TMS write-back
        r_confirm = client.post(f"/api/chat/{cid}/messages", json={"text": "Yes"})
        assert r_confirm.status_code == 200
        conf_body = r_confirm.json()
        assert conf_body["detected_language"] == "kn"
        assert conf_body["state"] == ConversationState.RESOLVED.value
        assert _KANNADA_CHAR_RE.search(conf_body["replies"][0]["content"])
        assert reattempt_post.call_count == 1
        assert json.loads(reattempt_post.calls[0].request.content) == {
            "date": target_date,
            "slot": "morning",
            "note": "Rescheduled via NDR rescue chat",
        }

    # Verify stored DB state & every post-switch AI message is in Kannada
    async with session_factory() as session:
        conv_db = await session.get(Conversation, uuid.UUID(cid))
        assert conv_db is not None
        assert conv_db.detected_language == "kn"
        ai_msgs = (
            await session.execute(
                select(Message)
                .where(Message.conversation_id == conv_db.id, Message.sender == "AI")
                .order_by(Message.turn_index)
            )
        ).scalars().all()
        assert len(ai_msgs) == 7  # 1 initial Tamil + 6 Kannada replies
        assert ai_msgs[0].language == "ta"
        for msg in ai_msgs[1:]:
            assert msg.language == "kn"
            assert _KANNADA_CHAR_RE.search(msg.content)
    await engine.dispose()


@respx.mock
async def test_single_word_kannada_and_midflow_switch_preserves_pending_question(
    db_session: AsyncSession,
) -> None:
    """Typing 'Kannada' mid-flow switches language and retains pending confirmation/slot state."""
    awb = "DLVKNWORD1"
    target_date, offset = _next_non_sunday_date_and_offset()
    day_word = "tomorrow" if offset == 1 else "day after tomorrow"

    respx.get("https://tms.example/v1/ndr", params={"awb": awb}).mock(
        return_value=httpx.Response(200, json=_mock_ndr(awb, "FUTURE_DELIVERY_REQUESTED", lang="ta"))
    )

    async with TmsClient(
        "k", base_url="https://tms.example", rate_limiter=PriorityRateLimiter(100)
    ) as client:
        orch = ConversationOrchestrator(db_session, client, DeterministicNluProvider())
        conv, initial = await orch.start_eval_conversation(awb)
        assert conv.detected_language == "ta"
        assert _TAMIL_CHAR_RE.search(initial[0])

        # Customer selects date + slot in Tamil -> AWAITING_FINAL_CONFIRMATION
        r_slot = await orch.handle_customer_turn(conv.id, f"{day_word} kaalai")
        assert _TAMIL_CHAR_RE.search(r_slot[0])
        assert (await db_session.get(Conversation, conv.id)).state == ConversationState.AWAITING_FINAL_CONFIRMATION.value

        # Customer types bare "Kannada" -> switches to Kannada & re-prompts pending confirmation
        r_kn = await orch.handle_customer_turn(conv.id, "Kannada")
        conv_db = await db_session.get(Conversation, conv.id)
        assert conv_db.detected_language == "kn"
        assert conv_db.state == ConversationState.AWAITING_FINAL_CONFIRMATION.value
        assert _KANNADA_CHAR_RE.search(r_kn[0])
        assert target_date in r_kn[0]
        assert "morning" in r_kn[0]

        # Repeated "hi" never duplicates verbatim and never escalates to HUMAN_HANDOFF
        r_hi1 = await orch.handle_customer_turn(conv.id, "hi")
        r_hi2 = await orch.handle_customer_turn(conv.id, "hi")
        r_hi3 = await orch.handle_customer_turn(conv.id, "hi")
        assert r_hi1[0] != r_hi2[0]
        assert _KANNADA_CHAR_RE.search(r_hi1[0])
        assert _KANNADA_CHAR_RE.search(r_hi2[0])
        assert _KANNADA_CHAR_RE.search(r_hi3[0])
        assert (await db_session.get(Conversation, conv.id)).state == ConversationState.AWAITING_FINAL_CONFIRMATION.value


def test_language_switch_distinguished_from_ordinary_messages() -> None:
    assert detect_language_switch_request("Please continue this conversation in Kannada.") == "kn"
    assert detect_language_switch_request("Kannada") == "kn"
    assert detect_language_switch_request("Switch to Tamil please") == "ta"
    assert detect_language_switch_request("हिंदी में बात करें") == "hi"
    assert detect_language_switch_request("Speak in English") == "en"
    assert detect_language_switch_request("Not Tamil, please speak in Kannada") == "kn"

    # Place names in addresses must NOT trigger language switches
    assert detect_language_switch_request("Flat 12, Anna Nagar, Chennai, Tamil Nadu, 600001") is None
    assert detect_language_switch_request("House 4, Hindi Nagar, Pune 411021") is None
    assert detect_language_switch_request("hi") is None
    assert detect_language_switch_request("deliver tomorrow morning") is None


@respx.mock
async def test_complete_conversations_in_kannada_tamil_hindi_and_english(
    db_session: AsyncSession,
) -> None:
    """Complete end-to-end NDR rescue flows + confirmed TMS write-backs in all 4 languages."""
    target_date, offset = _next_non_sunday_date_and_offset()
    # Use Kannada/Tamil/Hindi/English native phrases for all 4 flows
    awb_kn = "DLVFULLKN1"
    awb_ta = "DLVFULLTA1"
    awb_hi = "DLVFULLHI1"
    awb_en = "DLVFULLEN1"

    respx.get("https://tms.example/v1/ndr", params={"awb": awb_kn}).mock(
        return_value=httpx.Response(200, json=_mock_ndr(awb_kn, "CUSTOMER_NOT_REACHABLE", lang="kn"))
    )
    respx.get(f"https://tms.example/v1/shipments/{awb_kn}").mock(
        return_value=httpx.Response(200, json=_mock_shipment(awb_kn))
    )
    kn_post = respx.post(f"https://tms.example/v1/shipments/{awb_kn}/reattempt").mock(
        return_value=httpx.Response(
            200,
            json=_mock_shipment(
                awb_kn, status="REATTEMPT_SCHEDULED", next_attempt={"date": target_date, "slot": "morning"}
            ),
        )
    )

    respx.get("https://tms.example/v1/ndr", params={"awb": awb_ta}).mock(
        return_value=httpx.Response(200, json=_mock_ndr(awb_ta, "ADDRESS_ISSUE", lang="ta"))
    )
    respx.get("https://tms.example/v1/pincodes/600001").mock(
        return_value=httpx.Response(200, json={"pincode": "600001", "valid": True, "serviceable": True})
    )
    ta_post = respx.post(f"https://tms.example/v1/shipments/{awb_ta}/address").mock(
        return_value=httpx.Response(200, json=_mock_shipment(awb_ta))
    )

    respx.get("https://tms.example/v1/ndr", params={"awb": awb_hi}).mock(
        return_value=httpx.Response(200, json=_mock_ndr(awb_hi, "COD_NOT_READY", lang="hi"))
    )
    hi_post = respx.post(f"https://tms.example/v1/shipments/{awb_hi}/payment-mode").mock(
        return_value=httpx.Response(
            200,
            json=_mock_shipment(
                awb_hi,
                payment_mode="PREPAID_PENDING",
                payment_link=f"https://pay.dellivery.example/{awb_hi}",
            ),
        )
    )

    respx.get("https://tms.example/v1/ndr", params={"awb": awb_en}).mock(
        return_value=httpx.Response(200, json=_mock_ndr(awb_en, "CUSTOMER_REFUSED", lang="en"))
    )
    en_post = respx.post(f"https://tms.example/v1/shipments/{awb_en}/rto").mock(
        return_value=httpx.Response(200, json=_mock_shipment(awb_en, status="RTO_CONFIRMED"))
    )

    async with TmsClient(
        "k", base_url="https://tms.example", rate_limiter=PriorityRateLimiter(100)
    ) as client:
        orch = ConversationOrchestrator(db_session, client, DeterministicNluProvider())

        # 1. Kannada reattempt
        c_kn, init_kn = await orch.start_eval_conversation(awb_kn)
        assert _KANNADA_CHAR_RE.search(init_kn[0])
        kn_day = "ನಾಳೆ" if offset == 1 else "ನಾಳಿದ್ದು"
        r_kn1 = await orch.handle_customer_turn(c_kn.id, f"{kn_day} ಬೆಳಿಗ್ಗೆ")
        assert _KANNADA_CHAR_RE.search(r_kn1[0])
        assert kn_post.call_count == 0
        r_kn2 = await orch.handle_customer_turn(c_kn.id, "ಹೌದು")
        assert _KANNADA_CHAR_RE.search(r_kn2[0])
        assert kn_post.call_count == 1
        assert (await db_session.get(Conversation, c_kn.id)).state == ConversationState.RESOLVED.value

        # 2. Tamil address update
        c_ta, init_ta = await orch.start_eval_conversation(awb_ta)
        assert _TAMIL_CHAR_RE.search(init_ta[0])
        r_ta1 = await orch.handle_customer_turn(
            c_ta.id, "முகவரி 45 அண்ணா சாலை, அப்பல்லோ அருகில், பின்கோடு 600001"
        )
        assert _TAMIL_CHAR_RE.search(r_ta1[0])
        assert ta_post.call_count == 0
        r_ta2 = await orch.handle_customer_turn(c_ta.id, "ஆம்")
        assert _TAMIL_CHAR_RE.search(r_ta2[0])
        assert ta_post.call_count == 1
        assert (await db_session.get(Conversation, c_ta.id)).state == ConversationState.RESOLVED.value

        # 3. Hindi prepaid
        c_hi, init_hi = await orch.start_eval_conversation(awb_hi)
        assert _DEVANAGARI_CHAR_RE.search(init_hi[0])
        r_hi1 = await orch.handle_customer_turn(c_hi.id, "ऑनलाइन भुगतान लिंक भेजें")
        assert _DEVANAGARI_CHAR_RE.search(r_hi1[0])
        assert "https://" not in r_hi1[0]
        assert hi_post.call_count == 0
        r_hi2 = await orch.handle_customer_turn(c_hi.id, "हाँ")
        assert _DEVANAGARI_CHAR_RE.search(r_hi2[0])
        assert f"https://pay.dellivery.example/{awb_hi}" in r_hi2[0]
        assert hi_post.call_count == 1
        assert (await db_session.get(Conversation, c_hi.id)).state == ConversationState.RESOLVED.value

        # 4. English RTO
        c_en, init_en = await orch.start_eval_conversation(awb_en)
        assert reply_matches_language_script(init_en[0], "en")
        r_en1 = await orch.handle_customer_turn(c_en.id, "Please cancel and return it")
        assert reply_matches_language_script(r_en1[0], "en")
        assert en_post.call_count == 0
        r_en2 = await orch.handle_customer_turn(c_en.id, "Yes, confirm")
        assert reply_matches_language_script(r_en2[0], "en")
        assert en_post.call_count == 1
        assert (await db_session.get(Conversation, c_en.id)).state == ConversationState.RESOLVED.value


async def test_gemini_nlu_provider_enforces_language_switch_and_persistence(monkeypatch) -> None:
    """
    Verify GeminiNluProvider:
    1. Accepts valid Gemini Kannada reply for switch/greeting.
    2. Prevents Gemini from flipping persisted 'kn' back to 'en' on 'hi'.
    3. Rejects Gemini reply_text if it uses the wrong script or falsely claims TMS success.
    """
    responses = [
        # Turn 1: explicit switch -> Gemini returns valid Kannada reply
        json.dumps(
            {
                "detected_language": "ta",  # intentionally wrong from model; must be overridden to kn
                "target_language": "ta",
                "intent": "unknown",
                "confidence": 0.9,
                "slots": {},
                "missing_fields": [],
                "requires_confirmation": False,
                "reply_text": "ಖಂಡಿತ! ಇನ್ನು ಮುಂದೆ ಕನ್ನಡದಲ್ಲೇ ಮಾತನಾಡೋಣ. ನಿಮ್ಮ ವಿತರಣೆಗೆ ಸೂಕ್ತವಾದ ದಿನಾಂಕ ಮತ್ತು ಸಮಯ ತಿಳಿಸಿ.",
            }
        ),
        # Turn 2: customer sends "hi" -> Gemini tries to flip to 'en' and writes English reply; must stay 'kn' and reject English reply_text
        json.dumps(
            {
                "detected_language": "en",
                "intent": "greeting",
                "confidence": 0.95,
                "slots": {},
                "missing_fields": [],
                "requires_confirmation": False,
                "reply_text": "Hello! How can I help with your order?",
            }
        ),
    ]

    class _FakeModels:
        async def generate_content(self, **kwargs):
            payload = responses.pop(0)
            return py_types.SimpleNamespace(
                text=payload,
                usage_metadata=py_types.SimpleNamespace(prompt_token_count=10, candidates_token_count=12),
            )

    class _FakeClient:
        def __init__(self, api_key: str) -> None:
            self.aio = py_types.SimpleNamespace(models=_FakeModels())

    fake_google = py_types.ModuleType("google")
    fake_genai = py_types.ModuleType("google.genai")
    fake_types = py_types.ModuleType("google.genai.types")

    class _FakeGenerateContentConfig:
        def __init__(self, **kwargs) -> None:
            pass

    fake_types.GenerateContentConfig = _FakeGenerateContentConfig
    fake_genai.Client = _FakeClient
    fake_genai.types = fake_types
    fake_google.genai = fake_genai

    monkeypatch.setitem(sys.modules, "google", fake_google)
    monkeypatch.setitem(sys.modules, "google.genai", fake_genai)
    monkeypatch.setitem(sys.modules, "google.genai.types", fake_types)

    provider = GeminiNluProvider()
    provider.settings = Settings(_env_file=None, llm_provider="gemini", gemini_api_key="fake-key")

    out1 = await provider.analyze_turn(
        NluContext(
            customer_text="Please continue this conversation in Kannada.",
            conversation_state=ConversationState.AWAITING_CUSTOMER.value,
            reason_code="CUSTOMER_NOT_REACHABLE",
            brand="Wakefit",
            preferred_language="ta",
        )
    )
    assert out1.intent == "language_switch"
    assert out1.detected_language == "kn"
    assert out1.target_language == "kn"
    assert out1.reply_text is not None and _KANNADA_CHAR_RE.search(out1.reply_text)

    out2 = await provider.analyze_turn(
        NluContext(
            customer_text="hi",
            conversation_state=ConversationState.AWAITING_CUSTOMER.value,
            reason_code="CUSTOMER_NOT_REACHABLE",
            brand="Wakefit",
            preferred_language="kn",
        )
    )
    assert out2.intent == "greeting"
    assert out2.detected_language == "kn"
    assert out2.reply_text is None  # English reply rejected because active language is Kannada
