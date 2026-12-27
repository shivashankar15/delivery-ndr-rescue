from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.time import utc_now
from app.models import Conversation, ConversationState, Message, NdrEvent, OptOut, Shipment
from app.workers.reminder_worker import ReminderWorker


async def _seed_conversation(
    session: AsyncSession,
    *,
    awb: str,
    state: str = ConversationState.AWAITING_CUSTOMER.value,
    human_takeover: bool = False,
    opted_out: bool = False,
    reminder_sent: bool = False,
    age_seconds: int = 3600,
) -> Conversation:
    created = utc_now() - timedelta(seconds=age_seconds)
    session.add(
        Shipment(
            awb=awb,
            brand="Plum",
            payment_mode="COD",
            cod_amount=499,
            tms_status="NDR",
            opted_out=opted_out,
            address_line1="10 MG Rd",
            address_city="Mumbai",
            address_pincode="400013",
            items_json=[],
        )
    )
    session.add(
        NdrEvent(
            ndr_id=f"NDR_{awb}",
            awb=awb,
            reason_code="CUSTOMER_NOT_REACHABLE",
            courier_remark="Phone off",
            attempt_no=1,
            attempted_at=created,
            tms_ndr_status="open",
        )
    )
    if opted_out:
        session.add(OptOut(awb=awb, phone_hash=f"hash_{awb}", source="CUSTOMER_STOP", tms_synced=True))
    await session.flush()

    conv = Conversation(
        ndr_id=f"NDR_{awb}",
        awb=awb,
        state=state,
        detected_language="en",
        human_takeover=human_takeover,
        reminder_sent=reminder_sent,
        first_outreach_at=created,
        last_agent_message_at=created,
        created_at=created,
    )
    session.add(conv)
    await session.commit()
    return conv


async def test_one_time_reminder_survives_restart_and_respects_guards(
    db_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with db_session_factory() as session:
        c_due = await _seed_conversation(session, awb="DLVR1", age_seconds=120)
        c_stop = await _seed_conversation(session, awb="DLVR2", opted_out=True, age_seconds=120)
        c_ht = await _seed_conversation(session, awb="DLVR3", human_takeover=True, age_seconds=120)
        c_res = await _seed_conversation(
            session, awb="DLVR4", state=ConversationState.RESOLVED.value, age_seconds=120
        )
        c_cls = await _seed_conversation(
            session, awb="DLVR5", state=ConversationState.CLOSED.value, age_seconds=120
        )

    # First worker instance (short dev-friendly 30s threshold)
    worker1 = ReminderWorker(db_session_factory, reminder_after_seconds=30)
    stats1 = await worker1.process_due_reminders(now_utc=utc_now())
    assert stats1.reminders_sent == 1
    assert stats1.escalated_no_reply == 0

    # Simulate application restart with a brand-new ReminderWorker instance -> must NOT send a 2nd reminder
    worker2 = ReminderWorker(db_session_factory, reminder_after_seconds=30)
    stats2 = await worker2.process_due_reminders(now_utc=utc_now() + timedelta(seconds=5))
    assert stats2.reminders_sent == 0

    # After another cutoff period with still no reply -> escalates to HUMAN_HANDOFF
    stats3 = await worker2.process_due_reminders(now_utc=utc_now() + timedelta(seconds=60))
    assert stats3.reminders_sent == 0
    assert stats3.escalated_no_reply == 1

    async with db_session_factory() as session:
        c_due_db = await session.get(Conversation, c_due.id)
        assert c_due_db.reminder_sent is True
        assert c_due_db.state == ConversationState.HUMAN_HANDOFF.value
        assert c_due_db.resolution_action == "no_reply"

        msgs = (
            await session.execute(select(Message).where(Message.conversation_id == c_due.id))
        ).scalars().all()
        assert len(msgs) == 1

        for other_id in (c_stop.id, c_ht.id, c_res.id, c_cls.id):
            other = await session.get(Conversation, other_id)
            assert other.reminder_sent is False
