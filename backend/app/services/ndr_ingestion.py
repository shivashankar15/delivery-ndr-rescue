from dataclasses import dataclass

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.logging import get_logger, hash_phone, mask_phone
from app.core.time import utc_now
from app.models.audit_log import AuditLog
from app.models.conversation import Conversation, ConversationState
from app.models.ndr_event import NdrEvent
from app.models.opt_out import OptOut
from app.models.shipment import Shipment
from app.schemas.tms import TmsNdrEvent

logger = get_logger(__name__)


@dataclass
class IngestionResult:
    shipment: Shipment
    ndr_event: NdrEvent
    is_new_ndr: bool
    should_contact: bool
    skip_reason: str | None = None


class NdrIngestionService:
    """Persists TMS NDR events and enforces deduplication and opt-out suppression."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.settings = get_settings()

    async def ingest_event(self, event: TmsNdrEvent) -> IngestionResult:
        phone_digest = (
            hash_phone(event.customer.phone, self.settings.pii_hash_salt)
            if event.customer.phone
            else None
        )
        masked_phone = mask_phone(event.customer.phone)

        shipment = await self.session.get(Shipment, event.awb)
        if shipment is None:
            shipment = Shipment(
                awb=event.awb,
                brand=event.brand,
                payment_mode=event.payment_mode,
                cod_amount=event.cod_amount,
                tms_status="NDR",
                opted_out=False,
                customer_name=event.customer.name,
                customer_phone_hash=phone_digest,
                customer_phone_masked=masked_phone,
                address_line1=event.address.line1,
                address_landmark=event.address.landmark,
                address_city=event.address.city,
                address_pincode=event.address.pincode,
                items_json=[item.model_dump() for item in event.items],
            )
            self.session.add(shipment)
            await self.session.flush()
        else:
            shipment.brand = event.brand
            shipment.cod_amount = event.cod_amount
            if not shipment.customer_phone_hash and phone_digest:
                shipment.customer_phone_hash = phone_digest
            if not shipment.customer_phone_masked and masked_phone:
                shipment.customer_phone_masked = masked_phone
            shipment.updated_at = utc_now()

        ndr_event = await self.session.get(NdrEvent, event.ndr_id)
        is_new_ndr = ndr_event is None
        if ndr_event is None:
            ndr_event = NdrEvent(
                ndr_id=event.ndr_id,
                awb=event.awb,
                reason_code=event.reason_code,
                courier_remark=event.courier_remark,
                attempt_no=event.attempt_no,
                attempted_at=event.attempted_at,
                tms_ndr_status=event.status,
                preferred_language=event.customer.preferred_language,
            )
            self.session.add(ndr_event)
            await self.session.flush()
        else:
            ndr_event.tms_ndr_status = event.status

        # Check local opt-out suppression by AWB or phone hash
        opt_out_stmt = select(OptOut).where(
            or_(
                OptOut.awb == event.awb,
                OptOut.phone_hash == phone_digest if phone_digest else False,
            )
        )
        opt_out_row = (await self.session.execute(opt_out_stmt)).scalar_one_or_none()
        if shipment.opted_out or opt_out_row is not None:
            shipment.opted_out = True
            return IngestionResult(
                shipment=shipment,
                ndr_event=ndr_event,
                is_new_ndr=is_new_ndr,
                should_contact=False,
                skip_reason="OPTED_OUT",
            )

        # Never re-contact a shipment already handled by an active or completed conversation
        existing_conv_stmt = select(Conversation).where(
            or_(Conversation.ndr_id == event.ndr_id, Conversation.awb == event.awb)
        )
        existing_conv = (await self.session.execute(existing_conv_stmt)).scalars().first()
        if existing_conv is not None:
            return IngestionResult(
                shipment=shipment,
                ndr_event=ndr_event,
                is_new_ndr=is_new_ndr,
                should_contact=False,
                skip_reason=f"EXISTING_CONVERSATION:{existing_conv.state}",
            )

        if is_new_ndr:
            self.session.add(
                AuditLog(
                    entity_type="ndr_event",
                    entity_id=event.ndr_id,
                    event_type="NDR_INGESTED",
                    actor="SYSTEM",
                    metadata_json={
                        "awb": event.awb,
                        "reason_code": event.reason_code,
                        "attempt_no": event.attempt_no,
                    },
                )
            )

        return IngestionResult(
            shipment=shipment,
            ndr_event=ndr_event,
            is_new_ndr=is_new_ndr,
            should_contact=event.status == "open",
        )
