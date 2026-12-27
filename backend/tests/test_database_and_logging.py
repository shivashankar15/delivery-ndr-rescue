import json
import logging
from datetime import datetime, timezone

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import PiiRedactingFormatter, hash_awb, hash_phone
from app.models import Conversation, ConversationState, NdrEvent, Shipment


async def test_database_connectivity_and_schema(db_session: AsyncSession) -> None:
    res = await db_session.execute(text("SELECT 1"))
    assert res.scalar_one() == 1

    shipment = Shipment(
        awb="DLVTEST001",
        brand="Wakefit",
        payment_mode="COD",
        cod_amount=499,
        tms_status="NDR",
        address_line1="Flat 101",
        address_city="Bengaluru",
        address_pincode="560038",
        items_json=[{"sku": "SKU1", "name": "Pillow", "qty": 1}],
    )
    db_session.add(shipment)
    ndr = NdrEvent(
        ndr_id="NDRTEST001",
        awb="DLVTEST001",
        reason_code="CUSTOMER_NOT_REACHABLE",
        courier_remark="Phone off",
        attempt_no=1,
        attempted_at=datetime.now(timezone.utc),
        tms_ndr_status="open",
    )
    db_session.add(ndr)
    await db_session.commit()

    conv = Conversation(
        ndr_id="NDRTEST001",
        awb="DLVTEST001",
        state=ConversationState.OUTREACH_SENT.value,
        detected_language="en",
        human_takeover=False,
        reminder_sent=False,
    )
    db_session.add(conv)
    await db_session.commit()

    loaded = (
        await db_session.execute(select(Conversation).where(Conversation.ndr_id == "NDRTEST001"))
    ).scalar_one()
    assert loaded.id is not None
    assert loaded.created_at is not None


async def test_invalid_conversation_state_rejected(db_session: AsyncSession) -> None:
    db_session.add(
        Shipment(
            awb="DLVTEST002",
            brand="Plum",
            payment_mode="COD",
            cod_amount=299,
            tms_status="NDR",
            address_line1="12 MG Road",
            address_city="Mumbai",
            address_pincode="400013",
            items_json=[],
        )
    )
    db_session.add(
        NdrEvent(
            ndr_id="NDRTEST002",
            awb="DLVTEST002",
            reason_code="ADDRESS_ISSUE",
            courier_remark="Missing house no",
            attempt_no=1,
            attempted_at=datetime.now(timezone.utc),
            tms_ndr_status="open",
        )
    )
    await db_session.flush()

    db_session.add(
        Conversation(
            ndr_id="NDRTEST002",
            awb="DLVTEST002",
            state="INVALID_STATE",
            detected_language="en",
        )
    )
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()


def test_pii_redacting_log_formatter() -> None:
    formatter = PiiRedactingFormatter()
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Customer 9876543210 replied",
        args=(),
        exc_info=None,
    )
    record.extra_fields = {
        "awb": "DLV123",
        "phone": "9876543210",
        "address": "Flat 302, Shanti Apartments",
    }
    output = formatter.format(record)
    parsed = json.loads(output)
    assert "9876543210" not in output
    assert "Shanti Apartments" not in output
    assert "DLV123" not in output
    assert parsed["context"]["phone"] == "[REDACTED]"
    assert parsed["context"]["address"] == "[REDACTED]"
    assert parsed["context"]["awb"] == hash_awb("DLV123")


def test_hash_phone_deterministic() -> None:
    h1 = hash_phone("+91 9876543210", "salt1")
    h2 = hash_phone("9876543210", "salt1")
    h3 = hash_phone("9876543210", "salt2")
    assert h1 == h2
    assert h1 != h3
