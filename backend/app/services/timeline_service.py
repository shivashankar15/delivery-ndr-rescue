from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import scrub_pii_text, scrub_pii_value
from app.models import AuditLog, Conversation, Message, NdrEvent, OptOut, Shipment, TmsWriteOutbox
from app.schemas.ops import TimelineEntry


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


_AUDIT_TITLE_MAP = {
    "NDR_INGESTED": ("NDR detected by poller", "ndr"),
    "CONVERSATION_STARTED": ("Customer contacted", "chat"),
    "ONE_TIME_REMINDER_SENT": ("One-time reminder sent", "system"),
    "NO_REPLY_HANDED_TO_OPS": ("No reply — handed off to ops", "system"),
    "PINCODE_VALIDATED": ("Pincode validated with TMS", "tms"),
    "ADDRESS_COLLECTED": ("Address details collected", "chat"),
    "CUSTOMER_CONFIRMED_ACTION": ("Customer confirmed resolution", "chat"),
    "TMS_ACTION_SUBMITTED": ("TMS action submitted", "tms"),
    "TMS_WRITE_SUCCEEDED_REATTEMPT": ("Re-attempt scheduled in TMS", "tms"),
    "TMS_WRITE_SUCCEEDED_ADDRESS": ("Address updated in TMS", "tms"),
    "TMS_WRITE_SUCCEEDED_PAYMENT-MODE": ("Prepaid payment link initiated", "tms"),
    "TMS_WRITE_SUCCEEDED_RTO": ("RTO confirmed in TMS", "tms"),
    "TMS_WRITE_SUCCEEDED_OPT-OUT": ("Opt-out synced with TMS", "tms"),
    "TMS_WRITE_RECONCILED_SUCCEEDED": ("TMS write reconciled as succeeded", "tms"),
    "TMS_WRITE_VALIDATION_ERROR": ("TMS validation rejected write", "tms"),
    "TMS_WRITE_AUTH_ERROR": ("TMS authentication rejected write", "tms"),
    "TMS_WRITE_DEFERRED_PRE_SEND": ("TMS write deferred before upstream send", "tms"),
    "TMS_PREWRITE_DEFERRED_PRE_SEND": ("TMS pre-write check deferred before send", "tms"),
    "TMS_PREWRITE_DEFERRED_TRANSIENT": ("TMS pre-write check deferred on transient error", "tms"),
    "TMS_WRITE_TRANSIENT_HUMAN_REVIEW": ("TMS write flagged after transient failure", "tms"),
    "TMS_WRITE_AMBIGUOUS_HUMAN_REVIEW": ("Ambiguous TMS failure — flagged for review", "tms"),
    "TMS_WRITE_FLAGGED_HUMAN_REVIEW": ("TMS write flagged for human review", "tms"),
    "DUPLICATE_REATTEMPT_BLOCKED": ("Duplicate re-attempt blocked", "system"),
    "DUPLICATE_REATTEMPT_PREVENTED_BY_TMS_CHECK": ("Duplicate re-attempt prevented by TMS check", "system"),
    "HUMAN_TAKEOVER": ("Human operator took over conversation", "operator"),
    "HUMAN_RELEASED": ("Conversation released back to AI", "operator"),
    "OPERATOR_MESSAGE_SENT": ("Operator sent message", "operator"),
    "CLOSED_POLITELY_ABUSIVE_CUSTOMER": ("Closed politely after abusive message", "system"),
}


class TimelineService:
    """Builds a chronologically ordered, PII-safe event timeline from persisted records."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_shipment_timeline(self, awb: str) -> list[TimelineEntry] | None:
        shipment = await self.session.get(Shipment, awb)
        if shipment is None:
            return None

        entries: list[TimelineEntry] = []

        ndrs = (
            await self.session.execute(select(NdrEvent).where(NdrEvent.awb == awb))
        ).scalars().all()
        convs = (
            await self.session.execute(select(Conversation).where(Conversation.awb == awb))
        ).scalars().all()
        conv_ids = [c.id for c in convs]

        for ndr in ndrs:
            entries.append(
                TimelineEntry(
                    timestamp=_ensure_utc(ndr.attempted_at),
                    event_key="NDR_CREATED",
                    title="NDR created (delivery attempt failed)",
                    category="ndr",
                    actor="TMS",
                    detail=f"{ndr.reason_code} — {ndr.courier_remark} (Attempt #{ndr.attempt_no})",
                    metadata={"ndr_id": ndr.ndr_id, "reason_code": ndr.reason_code},
                )
            )
            entries.append(
                TimelineEntry(
                    timestamp=_ensure_utc(ndr.ingested_at),
                    event_key="NDR_DETECTED",
                    title="NDR detected and ingested",
                    category="ndr",
                    actor="SYSTEM",
                    detail=f"Ingested {ndr.ndr_id} ({ndr.tms_ndr_status})",
                    metadata={"ndr_id": ndr.ndr_id},
                )
            )

        if conv_ids:
            msgs = (
                await self.session.execute(
                    select(Message).where(Message.conversation_id.in_(conv_ids))
                )
            ).scalars().all()
            for msg in msgs:
                if msg.sender == "CUSTOMER":
                    title, cat = "Customer message", "chat"
                elif msg.sender == "AI":
                    title, cat = "AI response", "chat"
                elif msg.sender == "HUMAN":
                    title, cat = "Operator message", "operator"
                else:
                    title, cat = "System event", "system"
                entries.append(
                    TimelineEntry(
                        timestamp=_ensure_utc(msg.created_at),
                        event_key=f"MESSAGE_{msg.sender}",
                        title=title,
                        category=cat,  # type: ignore[arg-type]
                        actor=msg.sender,
                        detail=scrub_pii_text(msg.content),
                        metadata={"language": msg.language, "turn_index": msg.turn_index},
                    )
                )

        # Audit logs matching shipment AWB or its conversation IDs
        entity_ids = [awb] + [str(cid) for cid in conv_ids] + [n.ndr_id for n in ndrs]
        audits = (
            await self.session.execute(
                select(AuditLog).where(AuditLog.entity_id.in_(entity_ids))
            )
        ).scalars().all()

        seen_audit_keys: set[tuple[str, str]] = set()
        for audit in audits:
            # Skip redundant NDR_INGESTED if already represented unless needed for metadata
            if audit.event_type in {"NDR_INGESTED", "OPERATOR_MESSAGE_SENT"}:
                continue
            dedup_key = (audit.event_type, _ensure_utc(audit.created_at).isoformat())
            if dedup_key in seen_audit_keys:
                continue
            seen_audit_keys.add(dedup_key)

            title, cat = _AUDIT_TITLE_MAP.get(
                audit.event_type, (audit.event_type.replace("_", " ").title(), "system")
            )
            entries.append(
                TimelineEntry(
                    timestamp=_ensure_utc(audit.created_at),
                    event_key=audit.event_type,
                    title=title,
                    category=cat,  # type: ignore[arg-type]
                    actor=audit.actor,
                    detail=f"{title} ({audit.actor})",
                    metadata=scrub_pii_value(audit.metadata_json or {}),
                )
            )

        opt_out = (
            await self.session.execute(select(OptOut).where(OptOut.awb == awb))
        ).scalar_one_or_none()
        if opt_out is not None:
            entries.append(
                TimelineEntry(
                    timestamp=_ensure_utc(opt_out.opted_out_at),
                    event_key="OPT_OUT",
                    title="Customer opted out (STOP)",
                    category="system",
                    actor=opt_out.source,
                    detail=f"Opt-out recorded (TMS synced: {opt_out.tms_synced})",
                    metadata={"tms_synced": opt_out.tms_synced},
                )
            )

        outbox_rows = (
            await self.session.execute(select(TmsWriteOutbox).where(TmsWriteOutbox.awb == awb))
        ).scalars().all()
        for ob in outbox_rows:
            if ob.status in {"FAILED_VALIDATION", "NEEDS_HUMAN_REVIEW"}:
                entries.append(
                    TimelineEntry(
                        timestamp=_ensure_utc(ob.updated_at),
                        event_key=f"TMS_OUTBOX_{ob.status}",
                        title=f"TMS {ob.action_type} {ob.status.lower().replace('_', ' ')}",
                        category="tms",
                        actor="TMS",
                        detail=scrub_pii_text(ob.last_error or ob.status),
                        metadata={"action_type": ob.action_type, "attempts": ob.attempts},
                    )
                )

        _CAUSAL_ORDER = {
            "NDR_CREATED": 10,
            "NDR_DETECTED": 20,
            "CONVERSATION_STARTED": 30,
            "MESSAGE_AI": 40,
            "MESSAGE_CUSTOMER": 45,
            "MESSAGE_SYSTEM": 46,
            "MESSAGE_HUMAN": 47,
            "PINCODE_VALIDATED": 50,
            "ADDRESS_COLLECTED": 55,
            "CUSTOMER_CONFIRMED_ACTION": 60,
            "TMS_ACTION_SUBMITTED": 70,
            "TMS_WRITE_SUCCEEDED_REATTEMPT": 80,
            "TMS_WRITE_SUCCEEDED_ADDRESS": 80,
            "TMS_WRITE_SUCCEEDED_PAYMENT-MODE": 80,
            "TMS_WRITE_SUCCEEDED_RTO": 80,
            "TMS_WRITE_SUCCEEDED_OPT-OUT": 80,
            "TMS_WRITE_RECONCILED_SUCCEEDED": 80,
            "HUMAN_TAKEOVER": 90,
            "HUMAN_RELEASED": 95,
            "OPT_OUT": 99,
        }
        entries.sort(key=lambda e: (e.timestamp, _CAUSAL_ORDER.get(e.event_key, 50)))
        return entries
