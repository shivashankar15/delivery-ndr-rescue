import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.language import LanguageCode, localized_text, normalize_initial_language
from app.core.logging import get_logger
from app.core.time import utc_now
from app.models.audit_log import AuditLog
from app.models.brand_config import BrandConfig
from app.models.conversation import Conversation, ConversationState
from app.models.message import Message
from app.models.opt_out import OptOut
from app.models.shipment import Shipment

logger = get_logger(__name__)

_REMINDABLE_STATES = (
    ConversationState.INITIATED.value,
    ConversationState.AWAITING_CUSTOMER.value,
    ConversationState.COLLECTING_SLOT.value,
    ConversationState.COLLECTING_ADDRESS.value,
    ConversationState.COLLECTING_LANDMARK.value,
    ConversationState.COLLECTING_PAYMENT_CONFIRMATION.value,
    ConversationState.AWAITING_FINAL_CONFIRMATION.value,
)


@dataclass
class ReminderSweepStats:
    reminders_sent: int = 0
    escalated_no_reply: int = 0


class ReminderWorker:
    """
    Background one-time reminder and no-reply ops-handoff worker.
    Guarantees at most ONE reminder per conversation, surviving restarts via
    persisted reminder_sent flags and skipping opted-out, closed, resolved, or
    human-takeover conversations.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        reminder_after_seconds: int = 1800,
        poll_interval_seconds: int = 30,
    ) -> None:
        self.session_factory = session_factory
        self.reminder_after_seconds = reminder_after_seconds
        self.poll_interval_seconds = poll_interval_seconds
        self._stop_event = asyncio.Event()

    async def process_due_reminders(
        self, *, now_utc: datetime | None = None
    ) -> ReminderSweepStats:
        now = now_utc or utc_now()
        cutoff = now - timedelta(seconds=self.reminder_after_seconds)
        stats = ReminderSweepStats()

        async with self.session_factory() as session:
            brand_configs = {
                cfg.brand_name: cfg
                for cfg in (await session.execute(select(BrandConfig))).scalars().all()
            }

            # 1. Send ONE reminder where due and no customer reply yet
            stmt = (
                select(Conversation, Shipment)
                .join(Shipment, Shipment.awb == Conversation.awb)
                .where(
                    Conversation.reminder_sent.is_(False),
                    Conversation.human_takeover.is_(False),
                    Conversation.state.in_(_REMINDABLE_STATES),
                    Shipment.opted_out.is_(False),
                    Conversation.last_customer_message_at.is_(None),
                )
            )
            rows = (await session.execute(stmt)).all()

            for conv, shipment in rows:
                cfg = brand_configs.get(shipment.brand)
                if cfg is not None and not cfg.reminder_enabled:
                    continue
                after_seconds = (
                    cfg.reminder_after_seconds
                    if cfg is not None and cfg.reminder_after_seconds is not None
                    else self.reminder_after_seconds
                )
                effective_cutoff = now - timedelta(seconds=after_seconds)
                ref_ts = conv.last_agent_message_at or conv.created_at
                if ref_ts.tzinfo is None:
                    ref_ts = ref_ts.replace(tzinfo=effective_cutoff.tzinfo)
                if ref_ts > effective_cutoff:
                    continue

                opt_out_exists = (
                    await session.execute(
                        select(OptOut.id).where(
                            or_(
                                OptOut.awb == shipment.awb,
                                OptOut.phone_hash == shipment.customer_phone_hash
                                if shipment.customer_phone_hash
                                else False,
                            )
                        )
                    )
                ).scalar_one_or_none()
                if opt_out_exists is not None:
                    shipment.opted_out = True
                    conv.state = ConversationState.OPTED_OUT.value
                    continue

                lang: LanguageCode = normalize_initial_language(conv.detected_language)
                reminder_msg = localized_text(
                    "reminder", lang, brand=shipment.brand, awb=shipment.awb
                )

                next_turn = (conv.turn_count + 1) * 2 + 1
                session.add(
                    Message(
                        conversation_id=conv.id,
                        sender="AI",
                        content=reminder_msg,
                        language=lang,
                        turn_index=next_turn,
                    )
                )
                conv.reminder_sent = True
                conv.reminder_sent_at = now
                conv.last_agent_message_at = now
                conv.updated_at = now
                session.add(
                    AuditLog(
                        entity_type="conversation",
                        entity_id=str(conv.id),
                        event_type="ONE_TIME_REMINDER_SENT",
                        actor="SYSTEM",
                        metadata_json={"awb": shipment.awb, "lang": lang},
                    )
                )
                stats.reminders_sent += 1

            # 2. Hand off to Ops if reminder already sent and customer still did not reply after cutoff
            handoff_stmt = (
                select(Conversation, Shipment)
                .join(Shipment, Shipment.awb == Conversation.awb)
                .where(
                    Conversation.reminder_sent.is_(True),
                    Conversation.reminder_sent_at.is_not(None),
                    Conversation.human_takeover.is_(False),
                    Conversation.state.in_(_REMINDABLE_STATES),
                    Shipment.opted_out.is_(False),
                    Conversation.last_customer_message_at.is_(None),
                )
            )
            handoff_rows = (await session.execute(handoff_stmt)).all()
            for conv, shipment in handoff_rows:
                cfg = brand_configs.get(shipment.brand)
                after_seconds = (
                    cfg.reminder_after_seconds
                    if cfg is not None and cfg.reminder_after_seconds is not None
                    else self.reminder_after_seconds
                )
                effective_cutoff = now - timedelta(seconds=after_seconds)
                rem_ts = conv.reminder_sent_at
                if rem_ts is None:
                    continue
                if rem_ts.tzinfo is None:
                    rem_ts = rem_ts.replace(tzinfo=effective_cutoff.tzinfo)
                if rem_ts > effective_cutoff:
                    continue
                conv.state = ConversationState.HUMAN_HANDOFF.value
                conv.resolution_action = "no_reply"
                conv.resolved_at = now
                conv.updated_at = now
                session.add(
                    AuditLog(
                        entity_type="conversation",
                        entity_id=str(conv.id),
                        event_type="NO_REPLY_HANDED_TO_OPS",
                        actor="SYSTEM",
                        metadata_json={"awb": shipment.awb},
                    )
                )
                stats.escalated_no_reply += 1

            await session.commit()

        return stats

    def request_stop(self) -> None:
        self._stop_event.set()

    async def run_forever(self) -> None:
        logger.info("Starting background one-time reminder worker")
        while not self._stop_event.is_set():
            try:
                stats = await self.process_due_reminders()
                if stats.reminders_sent or stats.escalated_no_reply:
                    logger.info(
                        "Reminder sweep complete",
                        extra={
                            "extra_fields": {
                                "reminders_sent": stats.reminders_sent,
                                "escalated_no_reply": stats.escalated_no_reply,
                            }
                        },
                    )
            except Exception as exc:  # pragma: no cover
                logger.exception(
                    "Unexpected error in reminder worker loop",
                    extra={"extra_fields": {"error": str(exc)}},
                )

            try:
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=self.poll_interval_seconds
                )
            except asyncio.TimeoutError:
                continue
