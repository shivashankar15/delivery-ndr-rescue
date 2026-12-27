import math
import uuid
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import utc_now
from app.models import (
    AuditLog,
    Conversation,
    ConversationState,
    Message,
    NdrEvent,
    Shipment,
    TmsWriteOutbox,
)
from app.schemas.ops import (
    ConversationDetailResponse,
    ConversationSummary,
    MessageResponse,
    OutboxSummary,
    PaginatedConversationsResponse,
    PaginatedShipmentsResponse,
    ShipmentDetailResponse,
    ShipmentQueueItem,
)


class OpsNotFoundError(Exception):
    pass


class OpsConflictError(Exception):
    pass


def _masked_customer_identifier(shipment: Shipment) -> str:
    if shipment.customer_phone_masked:
        return shipment.customer_phone_masked
    if shipment.customer_phone_hash:
        return f"ID-{shipment.customer_phone_hash[:6].upper()}"
    return "******"


def _to_outbox_summary(ob: TmsWriteOutbox) -> OutboxSummary:
    return OutboxSummary(
        id=ob.id,
        action_type=ob.action_type,
        idempotency_key=ob.idempotency_key,
        status=ob.status,
        attempts=ob.attempts,
        last_http_status=ob.last_http_status,
        last_error=ob.last_error,
        payload=ob.payload_json or {},
        created_at=ob.created_at,
        updated_at=ob.updated_at,
    )


class OpsService:
    """Backend query and intervention service for the Operations Command Center."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_shipments(
        self,
        *,
        search_awb: str | None = None,
        reason_code: str | None = None,
        state: str | None = None,
        brand: str | None = None,
        language: str | None = None,
        city: str | None = None,
        payment_mode: str | None = None,
        ownership: str | None = None,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
        sort_by: str = "last_activity_at",
        sort_dir: str = "desc",
        page: int = 1,
        per_page: int = 20,
    ) -> PaginatedShipmentsResponse:
        shipments = (await self.session.execute(select(Shipment))).scalars().all()
        ndrs = (await self.session.execute(select(NdrEvent))).scalars().all()
        convs = (await self.session.execute(select(Conversation))).scalars().all()

        latest_ndr: dict[str, NdrEvent] = {}
        for ndr in sorted(ndrs, key=lambda n: n.attempted_at):
            latest_ndr[ndr.awb] = ndr

        latest_conv: dict[str, Conversation] = {}
        for conv in sorted(convs, key=lambda c: c.created_at):
            latest_conv[conv.awb] = conv

        available_brands = sorted({s.brand for s in shipments})
        available_cities = sorted({s.address_city for s in shipments if s.address_city})

        rows: list[ShipmentQueueItem] = []
        for shp in shipments:
            ndr = latest_ndr.get(shp.awb)
            conv = latest_conv.get(shp.awb)

            row_owner: str = "UNASSIGNED"
            if conv is not None:
                row_owner = "HUMAN" if conv.human_takeover else "AI"

            last_activity = (
                conv.updated_at
                if conv is not None
                else (ndr.attempted_at if ndr is not None else shp.updated_at)
            )
            if last_activity.tzinfo is None:
                last_activity = last_activity.replace(tzinfo=timezone.utc)

            if search_awb and search_awb.strip().lower() not in shp.awb.lower():
                continue
            if reason_code and (ndr is None or ndr.reason_code != reason_code):
                continue
            if state and (conv is None or conv.state != state):
                continue
            if brand and shp.brand != brand:
                continue
            if language and (conv is None or conv.detected_language != language):
                continue
            if city and shp.address_city.lower() != city.lower():
                continue
            if payment_mode and shp.payment_mode != payment_mode:
                continue
            if ownership and row_owner != ownership.upper():
                continue
            if date_from is not None:
                df = date_from if date_from.tzinfo else date_from.replace(tzinfo=timezone.utc)
                if last_activity < df:
                    continue
            if date_to is not None:
                dt = date_to if date_to.tzinfo else date_to.replace(tzinfo=timezone.utc)
                if last_activity > dt:
                    continue

            rows.append(
                ShipmentQueueItem(
                    awb=shp.awb,
                    brand=shp.brand,
                    customer_identifier=_masked_customer_identifier(shp),
                    city=shp.address_city,
                    pincode=shp.address_pincode,
                    reason_code=ndr.reason_code if ndr else "UNKNOWN",
                    courier_remark=ndr.courier_remark if ndr else "",
                    attempt_no=ndr.attempt_no if ndr else 1,
                    payment_mode=shp.payment_mode,
                    cod_amount=shp.cod_amount,
                    tms_status=shp.tms_status,
                    opted_out=shp.opted_out,
                    conversation_id=conv.id if conv else None,
                    conversation_state=conv.state if conv else None,
                    detected_language=conv.detected_language if conv else None,
                    ownership=row_owner,  # type: ignore[arg-type]
                    assigned_operator=conv.assigned_operator if conv else None,
                    resolution_action=conv.resolution_action if conv else None,
                    last_activity_at=last_activity,
                )
            )

        reverse = sort_dir.lower() != "asc"
        key_map = {
            "awb": lambda r: r.awb,
            "brand": lambda r: r.brand.lower(),
            "city": lambda r: r.city.lower(),
            "reason_code": lambda r: r.reason_code,
            "attempt_no": lambda r: r.attempt_no,
            "cod_amount": lambda r: r.cod_amount,
            "conversation_state": lambda r: r.conversation_state or "",
            "last_activity_at": lambda r: r.last_activity_at,
        }
        sort_fn = key_map.get(sort_by, key_map["last_activity_at"])
        rows.sort(key=sort_fn, reverse=reverse)

        total = len(rows)
        total_pages = max(1, math.ceil(total / per_page)) if total else 1
        start = (page - 1) * per_page
        paged = rows[start : start + per_page]

        return PaginatedShipmentsResponse(
            items=paged,
            total=total,
            page=page,
            per_page=per_page,
            total_pages=total_pages,
            available_brands=available_brands,
            available_cities=available_cities,
        )

    async def get_shipment_detail(self, awb: str) -> ShipmentDetailResponse:
        shp = await self.session.get(Shipment, awb)
        if shp is None:
            raise OpsNotFoundError(f"Shipment {awb} not found")

        ndrs = (
            await self.session.execute(
                select(NdrEvent).where(NdrEvent.awb == awb).order_by(NdrEvent.attempted_at.desc())
            )
        ).scalars().all()
        convs = (
            await self.session.execute(
                select(Conversation)
                .where(Conversation.awb == awb)
                .order_by(Conversation.created_at.desc())
            )
        ).scalars().all()
        outbox_rows = (
            await self.session.execute(
                select(TmsWriteOutbox)
                .where(TmsWriteOutbox.awb == awb)
                .order_by(TmsWriteOutbox.created_at.desc())
            )
        ).scalars().all()

        latest_ndr = ndrs[0] if ndrs else None
        latest_conv = convs[0] if convs else None

        return ShipmentDetailResponse(
            awb=shp.awb,
            brand=shp.brand,
            customer_identifier=_masked_customer_identifier(shp),
            payment_mode=shp.payment_mode,
            cod_amount=shp.cod_amount,
            tms_status=shp.tms_status,
            opted_out=shp.opted_out,
            address_line1=shp.address_line1,
            address_landmark=shp.address_landmark,
            address_city=shp.address_city,
            address_pincode=shp.address_pincode,
            next_attempt_date=shp.next_attempt_date.isoformat() if shp.next_attempt_date else None,
            next_attempt_slot=shp.next_attempt_slot,
            payment_link=shp.payment_link,
            items=list(shp.items_json or []),
            latest_ndr=(
                {
                    "ndr_id": latest_ndr.ndr_id,
                    "reason_code": latest_ndr.reason_code,
                    "courier_remark": latest_ndr.courier_remark,
                    "attempt_no": latest_ndr.attempt_no,
                    "attempted_at": latest_ndr.attempted_at.isoformat(),
                    "tms_ndr_status": latest_ndr.tms_ndr_status,
                    "preferred_language": latest_ndr.preferred_language,
                }
                if latest_ndr
                else None
            ),
            conversation_id=latest_conv.id if latest_conv else None,
            conversation_state=latest_conv.state if latest_conv else None,
            outbox_history=[_to_outbox_summary(ob) for ob in outbox_rows],
        )

    async def list_conversations(
        self,
        *,
        state: str | None = None,
        human_takeover: bool | None = None,
        page: int = 1,
        per_page: int = 20,
    ) -> PaginatedConversationsResponse:
        stmt = (
            select(Conversation, Shipment, NdrEvent)
            .join(Shipment, Shipment.awb == Conversation.awb)
            .join(NdrEvent, NdrEvent.ndr_id == Conversation.ndr_id)
            .order_by(Conversation.updated_at.desc())
        )
        if state:
            stmt = stmt.where(Conversation.state == state)
        if human_takeover is not None:
            stmt = stmt.where(Conversation.human_takeover.is_(human_takeover))

        all_rows = (await self.session.execute(stmt)).all()
        total = len(all_rows)
        start = (page - 1) * per_page
        sliced = all_rows[start : start + per_page]

        items = [
            ConversationSummary(
                id=conv.id,
                ndr_id=conv.ndr_id,
                awb=conv.awb,
                brand=shp.brand,
                city=shp.address_city,
                reason_code=ndr.reason_code,
                state=conv.state,
                detected_language=conv.detected_language,
                human_takeover=conv.human_takeover,
                assigned_operator=conv.assigned_operator,
                takeover_at=conv.takeover_at,
                released_at=conv.released_at,
                reminder_sent=conv.reminder_sent,
                resolution_action=conv.resolution_action,
                turn_count=conv.turn_count,
                updated_at=conv.updated_at,
            )
            for conv, shp, ndr in sliced
        ]
        return PaginatedConversationsResponse(
            items=items, total=total, page=page, per_page=per_page
        )

    async def get_conversation_detail(
        self, conversation_id: uuid.UUID
    ) -> ConversationDetailResponse:
        conv = await self.session.get(Conversation, conversation_id)
        if conv is None:
            raise OpsNotFoundError(f"Conversation {conversation_id} not found")

        shipment_detail = await self.get_shipment_detail(conv.awb)
        msgs = (
            await self.session.execute(
                select(Message)
                .where(Message.conversation_id == conv.id)
                .order_by(Message.turn_index, Message.created_at)
            )
        ).scalars().all()

        return ConversationDetailResponse(
            id=conv.id,
            ndr_id=conv.ndr_id,
            awb=conv.awb,
            state=conv.state,
            detected_language=conv.detected_language,
            human_takeover=conv.human_takeover,
            assigned_operator=conv.assigned_operator,
            takeover_at=conv.takeover_at,
            released_at=conv.released_at,
            reminder_sent=conv.reminder_sent,
            reminder_sent_at=conv.reminder_sent_at,
            draft_action=conv.draft_action_json,
            resolution_action=conv.resolution_action,
            turn_count=conv.turn_count,
            estimated_cost_inr=float(conv.estimated_cost_inr or 0),
            first_outreach_at=conv.first_outreach_at,
            resolved_at=conv.resolved_at,
            shipment=shipment_detail,
            messages=[
                MessageResponse(
                    id=m.id,
                    sender=m.sender,
                    content=m.content,
                    language=m.language,
                    turn_index=m.turn_index,
                    created_at=m.created_at,
                )
                for m in msgs
            ],
            outbox_history=shipment_detail.outbox_history,
        )

    async def _next_turn_index(self, conversation_id: uuid.UUID) -> int:
        max_turn = (
            await self.session.execute(
                select(func.max(Message.turn_index)).where(
                    Message.conversation_id == conversation_id
                )
            )
        ).scalar_one()
        return (max_turn if max_turn is not None else -1) + 1

    async def takeover_conversation(
        self, conversation_id: uuid.UUID, operator_id: str
    ) -> ConversationDetailResponse:
        conv = await self.session.get(Conversation, conversation_id)
        if conv is None:
            raise OpsNotFoundError(f"Conversation {conversation_id} not found")
        if conv.state == ConversationState.OPTED_OUT.value:
            raise OpsConflictError("Cannot take over an opted-out conversation")

        now = utc_now()
        conv.human_takeover = True
        conv.assigned_operator = operator_id
        conv.takeover_at = now
        if conv.state not in {ConversationState.RESOLVED.value, ConversationState.CLOSED.value}:
            conv.state = ConversationState.HUMAN_HANDOFF.value
        conv.updated_at = now

        turn_idx = await self._next_turn_index(conv.id)
        self.session.add(
            Message(
                conversation_id=conv.id,
                sender="SYSTEM",
                content=f"Operator {operator_id} took over the conversation.",
                language=conv.detected_language,
                turn_index=turn_idx,
            )
        )
        self.session.add(
            AuditLog(
                entity_type="conversation",
                entity_id=str(conv.id),
                event_type="HUMAN_TAKEOVER",
                actor=operator_id,
                metadata_json={"awb": conv.awb, "operator": operator_id},
            )
        )
        await self.session.commit()
        return await self.get_conversation_detail(conv.id)

    async def release_conversation(
        self, conversation_id: uuid.UUID, operator_id: str
    ) -> ConversationDetailResponse:
        conv = await self.session.get(Conversation, conversation_id)
        if conv is None:
            raise OpsNotFoundError(f"Conversation {conversation_id} not found")

        now = utc_now()
        conv.human_takeover = False
        conv.released_at = now
        conv.updated_at = now

        if conv.state == ConversationState.HUMAN_HANDOFF.value:
            draft = conv.draft_action_json or {}
            if draft.get("action") == "payment-mode":
                conv.state = ConversationState.COLLECTING_PAYMENT_CONFIRMATION.value
            elif draft.get("action") in {"reattempt", "address_update", "rto"} and all(
                v is not None for k, v in draft.items() if not str(k).startswith("_")
            ):
                conv.state = ConversationState.AWAITING_FINAL_CONFIRMATION.value
            else:
                conv.state = ConversationState.AWAITING_CUSTOMER.value

        turn_idx = await self._next_turn_index(conv.id)
        self.session.add(
            Message(
                conversation_id=conv.id,
                sender="SYSTEM",
                content=f"Operator {operator_id} released the conversation back to AI.",
                language=conv.detected_language,
                turn_index=turn_idx,
            )
        )
        self.session.add(
            AuditLog(
                entity_type="conversation",
                entity_id=str(conv.id),
                event_type="HUMAN_RELEASED",
                actor=operator_id,
                metadata_json={"awb": conv.awb, "restored_state": conv.state},
            )
        )
        await self.session.commit()
        return await self.get_conversation_detail(conv.id)

    async def send_operator_message(
        self, conversation_id: uuid.UUID, operator_id: str, text: str
    ) -> ConversationDetailResponse:
        conv = await self.session.get(Conversation, conversation_id)
        if conv is None:
            raise OpsNotFoundError(f"Conversation {conversation_id} not found")

        shipment = await self.session.get(Shipment, conv.awb)
        if conv.state == ConversationState.OPTED_OUT.value or (shipment and shipment.opted_out):
            raise OpsConflictError("Customer opted out (STOP); messaging is permanently prohibited")

        now = utc_now()
        if not conv.human_takeover:
            conv.human_takeover = True
            conv.takeover_at = now
            conv.assigned_operator = operator_id
            if conv.state not in {ConversationState.RESOLVED.value, ConversationState.CLOSED.value}:
                conv.state = ConversationState.HUMAN_HANDOFF.value

        conv.last_agent_message_at = now
        conv.updated_at = now
        turn_idx = await self._next_turn_index(conv.id)
        self.session.add(
            Message(
                conversation_id=conv.id,
                sender="HUMAN",
                content=text,
                language=conv.detected_language,
                turn_index=turn_idx,
            )
        )
        self.session.add(
            AuditLog(
                entity_type="conversation",
                entity_id=str(conv.id),
                event_type="OPERATOR_MESSAGE_SENT",
                actor=operator_id,
                metadata_json={"awb": conv.awb},
            )
        )
        await self.session.commit()
        return await self.get_conversation_detail(conv.id)
