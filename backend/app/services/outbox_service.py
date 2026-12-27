import asyncio
import hashlib
import json
import uuid
from collections import defaultdict
from datetime import date, timedelta, timezone
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.core.time import utc_now
from app.integrations.tms_client import (
    TmsAmbiguousWriteError,
    TmsAuthError,
    TmsError,
    TmsGatewayPort,
    TmsGatewayPreSendError,
    TmsRateLimitError,
    TmsTransientError,
    TmsValidationError,
)
from app.models.audit_log import AuditLog
from app.models.opt_out import OptOut
from app.models.shipment import Shipment
from app.models.tms_write_outbox import OutboxStatus, TmsWriteOutbox
from app.schemas.tms import TmsShipment

logger = get_logger(__name__)

_IDEM_NAMESPACE = uuid.UUID("7a4e6b9c-2f85-4c6f-a319-74a7f24c1029")
_AWB_LOCKS: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


def build_operation_identity(
    awb: str,
    ndr_id: str | None,
    action_type: str,
    payload: dict[str, Any],
) -> str:
    """
    Deterministic operation identity ensuring retries reuse the exact same Idempotency-Key.
    For reattempt/rto/opt-out/payment-mode, at most one logical operation per (awb, ndr_id, action).
    For address updates, include canonical payload digest so a corrected address gets a new logical identity
    while retries of the same address reuse the same key.
    """
    ndr_part = ndr_id or "none"
    if action_type == "address":
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]
        return f"{awb}:{ndr_part}:{action_type}:{digest}"
    return f"{awb}:{ndr_part}:{action_type}"


def deterministic_idempotency_key(operation_identity: str) -> str:
    return str(uuid.uuid5(_IDEM_NAMESPACE, operation_identity))


class OutboxService:
    """
    Persists intended TMS writes in tms_write_outbox before execution,
    enforces shipment-level locking, prevents duplicate bookings, and
    reconciles ambiguous write failures via GET /v1/shipments/{awb}.
    """

    def __init__(self, session: AsyncSession, tms_client: TmsGatewayPort) -> None:
        self.session = session
        self.tms_client = tms_client

    _MAX_PRE_SEND_DEFERRALS = 5

    async def _count_presend_deferrals(self, awb: str, op_identity: str) -> int:
        rows = (
            await self.session.execute(
                select(AuditLog).where(
                    AuditLog.entity_type == "shipment",
                    AuditLog.entity_id == awb,
                    AuditLog.event_type.in_(
                        [
                            "TMS_PREWRITE_DEFERRED_PRE_SEND",
                            "TMS_PREWRITE_DEFERRED_TRANSIENT",
                            "TMS_WRITE_DEFERRED_PRE_SEND",
                        ]
                    ),
                )
            )
        ).scalars().all()
        return sum(
            1
            for r in rows
            if isinstance(r.metadata_json, dict)
            and r.metadata_json.get("operation_identity") == op_identity
        )

    async def _defer_presend(
        self,
        *,
        outbox: TmsWriteOutbox,
        awb: str,
        action_type: str,
        op_identity: str,
        actor: str,
        event_type: str,
        exc: TmsError,
        rollback_attempt: bool,
    ) -> TmsWriteOutbox:
        if rollback_attempt:
            # Confirmed pre-send rejections never consume TMS mutation retry budget.
            outbox.attempts = max(0, outbox.attempts - 1)
        prior_deferrals = await self._count_presend_deferrals(awb, op_identity)
        deferral_count = prior_deferrals + 1
        exhausted = deferral_count > self._MAX_PRE_SEND_DEFERRALS

        outbox.status = (
            OutboxStatus.NEEDS_HUMAN_REVIEW.value
            if exhausted
            else OutboxStatus.PENDING.value
        )
        outbox.last_http_status = exc.status_code
        outbox.last_error = str(exc)
        # Preserve upstream Retry-After without shortening; otherwise progressive backoff (5s..25s).
        delay_secs = (
            exc.retry_after_seconds
            if exc.retry_after_seconds
            else min(60, 5 * deferral_count)
        )
        outbox.next_retry_at = None if exhausted else utc_now() + timedelta(seconds=delay_secs)
        self.session.add(
            AuditLog(
                entity_type="shipment",
                entity_id=awb,
                event_type=event_type,
                actor=actor,
                metadata_json={
                    "action_type": action_type,
                    "operation_identity": op_identity,
                    "error_code": exc.error_code,
                    "retry_after_seconds": delay_secs,
                    "deferral_count": deferral_count,
                    "outbox_status": outbox.status,
                },
            )
        )
        await self.session.commit()
        return outbox

    async def _lock_shipment(self, awb: str) -> Shipment | None:
        stmt = select(Shipment).where(Shipment.awb == awb)
        bind = self.session.get_bind()
        if bind and bind.dialect.name != "sqlite":
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    def _matches_intended_state(
        action_type: str, payload: dict[str, Any], tms_shipment: TmsShipment
    ) -> bool:
        if action_type == "reattempt":
            return (
                tms_shipment.status == "REATTEMPT_SCHEDULED"
                and tms_shipment.next_attempt is not None
                and tms_shipment.next_attempt.date == payload.get("date")
                and tms_shipment.next_attempt.slot == payload.get("slot")
            )
        if action_type == "address":
            return (
                tms_shipment.address.line1 == payload.get("line1")
                and tms_shipment.address.pincode == payload.get("pincode")
            )
        if action_type == "payment-mode":
            return tms_shipment.payment_mode in {"PREPAID_PENDING", "PREPAID"}
        if action_type == "rto":
            return tms_shipment.status == "RTO_CONFIRMED"
        if action_type == "opt-out":
            return tms_shipment.opted_out is True
        return False

    @staticmethod
    def _has_conflicting_reattempt(payload: dict[str, Any], tms_shipment: TmsShipment) -> bool:
        if tms_shipment.status == "REATTEMPT_SCHEDULED" or any(
            entry.event == "REATTEMPT_SCHEDULED" for entry in tms_shipment.timeline
        ):
            if (
                tms_shipment.next_attempt
                and tms_shipment.next_attempt.date == payload.get("date")
                and tms_shipment.next_attempt.slot == payload.get("slot")
            ):
                return False
            return True
        return False

    def _apply_shipment_projection(
        self, shipment: Shipment | None, tms_shipment: TmsShipment, action_type: str
    ) -> None:
        if shipment is None:
            return
        shipment.tms_status = tms_shipment.status
        shipment.payment_mode = tms_shipment.payment_mode
        shipment.opted_out = tms_shipment.opted_out
        shipment.payment_link = tms_shipment.payment_link or shipment.payment_link
        shipment.address_line1 = tms_shipment.address.line1 or shipment.address_line1
        shipment.address_landmark = tms_shipment.address.landmark or shipment.address_landmark
        shipment.address_city = tms_shipment.address.city or shipment.address_city
        shipment.address_pincode = tms_shipment.address.pincode or shipment.address_pincode
        if tms_shipment.next_attempt:
            shipment.next_attempt_date = date.fromisoformat(tms_shipment.next_attempt.date)
            shipment.next_attempt_slot = tms_shipment.next_attempt.slot
        shipment.updated_at = utc_now()

        if action_type == "opt-out":
            shipment.opted_out = True

    async def _send_to_tms(
        self, awb: str, action_type: str, payload: dict[str, Any], idem_key: str
    ) -> TmsShipment:
        if action_type == "reattempt":
            return await self.tms_client.schedule_reattempt(
                awb,
                date_iso=payload["date"],
                slot=payload["slot"],
                note=payload.get("note", "Confirmed by customer via NDR chat"),
                idempotency_key=idem_key,
            )
        if action_type == "address":
            return await self.tms_client.update_address(
                awb,
                line1=payload["line1"],
                landmark=payload.get("landmark", ""),
                city=payload.get("city", ""),
                pincode=payload["pincode"],
                idempotency_key=idem_key,
            )
        if action_type == "payment-mode":
            return await self.tms_client.switch_to_prepaid(awb, idempotency_key=idem_key)
        if action_type == "rto":
            return await self.tms_client.confirm_rto(
                awb,
                reason=payload.get("reason", "Customer confirmed return"),
                idempotency_key=idem_key,
            )
        if action_type == "opt-out":
            return await self.tms_client.opt_out(awb, idempotency_key=idem_key)
        raise ValueError(f"Unsupported TMS outbox action_type: {action_type}")

    async def execute_write(
        self,
        *,
        awb: str,
        ndr_id: str | None,
        conversation_id: uuid.UUID | None,
        action_type: str,
        payload: dict[str, Any],
        actor: str = "AI",
    ) -> tuple[TmsWriteOutbox, TmsShipment | None]:
        """
        Execute an idempotent TMS write guarded by outbox persistence, shipment locking,
        and GET reconciliation on ambiguous failures.
        """
        op_identity = build_operation_identity(awb, ndr_id, action_type, payload)
        idem_key = deterministic_idempotency_key(op_identity)

        async with _AWB_LOCKS[awb]:
            shipment = await self._lock_shipment(awb)

            # Check for existing outbox record for this deterministic operation
            existing_res = await self.session.execute(
                select(TmsWriteOutbox).where(TmsWriteOutbox.operation_identity == op_identity)
            )
            outbox = existing_res.scalar_one_or_none()

            if outbox is not None:
                if outbox.status == OutboxStatus.SUCCEEDED.value:
                    logger.info(
                        "Outbox hit existing SUCCEEDED record; skipping duplicate TMS write",
                        extra={"extra_fields": {"awb": awb, "action_type": action_type}},
                    )
                    tms_shp = (
                        TmsShipment.model_validate(outbox.response_json)
                        if outbox.response_json
                        else None
                    )
                    return outbox, tms_shp
                if outbox.status == OutboxStatus.NEEDS_HUMAN_REVIEW.value:
                    logger.warning(
                        "Outbox operation flagged NEEDS_HUMAN_REVIEW; refusing automated retry",
                        extra={"extra_fields": {"awb": awb, "action_type": action_type}},
                    )
                    return outbox, None
            else:
                outbox = TmsWriteOutbox(
                    conversation_id=conversation_id,
                    awb=awb,
                    ndr_id=ndr_id,
                    action_type=action_type,
                    operation_identity=op_identity,
                    idempotency_key=idem_key,
                    payload_json=payload,
                    status=OutboxStatus.PENDING.value,
                )
                self.session.add(outbox)
                try:
                    await self.session.flush()
                except IntegrityError:
                    await self.session.rollback()
                    existing_res = await self.session.execute(
                        select(TmsWriteOutbox).where(TmsWriteOutbox.operation_identity == op_identity)
                    )
                    outbox = existing_res.scalar_one()
                    if outbox.status == OutboxStatus.SUCCEEDED.value:
                        tms_shp = (
                            TmsShipment.model_validate(outbox.response_json)
                            if outbox.response_json
                            else None
                        )
                        return outbox, tms_shp

            # Pre-write duplicate-booking guard for reattempt
            if action_type == "reattempt":
                prior_reattempt = await self.session.execute(
                    select(TmsWriteOutbox).where(
                        TmsWriteOutbox.awb == awb,
                        TmsWriteOutbox.action_type == "reattempt",
                        TmsWriteOutbox.id != outbox.id,
                        TmsWriteOutbox.status.in_(
                            [
                                OutboxStatus.SUCCEEDED.value,
                                OutboxStatus.IN_FLIGHT.value,
                                OutboxStatus.NEEDS_HUMAN_REVIEW.value,
                            ]
                        ),
                    )
                )
                if prior_reattempt.scalar_one_or_none() is not None:
                    outbox.status = OutboxStatus.NEEDS_HUMAN_REVIEW.value
                    outbox.last_error = "Blocked potential duplicate reattempt booking in local outbox"
                    self.session.add(
                        AuditLog(
                            entity_type="shipment",
                            entity_id=awb,
                            event_type="DUPLICATE_REATTEMPT_BLOCKED",
                            actor=actor,
                            metadata_json={"action_type": action_type, "ndr_id": ndr_id},
                        )
                    )
                    await self.session.commit()
                    return outbox, None

                # Also verify live TMS shipment state before booking reattempt
                try:
                    current_tms = await self.tms_client.get_shipment(awb)
                    if self._has_conflicting_reattempt(payload, current_tms):
                        outbox.status = OutboxStatus.NEEDS_HUMAN_REVIEW.value
                        outbox.last_error = "TMS already has a scheduled reattempt on shipment"
                        self._apply_shipment_projection(shipment, current_tms, action_type)
                        self.session.add(
                            AuditLog(
                                entity_type="shipment",
                                entity_id=awb,
                                event_type="DUPLICATE_REATTEMPT_PREVENTED_BY_TMS_CHECK",
                                actor=actor,
                                metadata_json={"tms_status": current_tms.status},
                            )
                        )
                        await self.session.commit()
                        return outbox, current_tms
                    if self._matches_intended_state(action_type, payload, current_tms):
                        outbox.status = OutboxStatus.SUCCEEDED.value
                        outbox.response_json = current_tms.model_dump()
                        self._apply_shipment_projection(shipment, current_tms, action_type)
                        await self.session.commit()
                        return outbox, current_tms
                except (TmsGatewayPreSendError, TmsRateLimitError) as exc:
                    logger.warning(
                        "Pre-write GET /shipments deferred by gateway pre-send/rate-limit condition",
                        extra={"extra_fields": {"awb": awb, "error_code": exc.error_code}},
                    )
                    await self._defer_presend(
                        outbox=outbox,
                        awb=awb,
                        action_type=action_type,
                        op_identity=op_identity,
                        actor=actor,
                        event_type="TMS_PREWRITE_DEFERRED_PRE_SEND",
                        exc=exc,
                        rollback_attempt=False,
                    )
                    return outbox, None

                except (TmsAuthError, TmsValidationError) as exc:
                    logger.warning(
                        "Pre-write GET /shipments rejected by non-retryable auth/validation error",
                        extra={
                            "extra_fields": {
                                "awb": awb,
                                "error_code": exc.error_code,
                                "status_code": exc.status_code,
                            }
                        },
                    )
                    outbox.status = OutboxStatus.NEEDS_HUMAN_REVIEW.value
                    outbox.last_http_status = exc.status_code
                    outbox.last_error = f"Pre-write shipment check failed: {exc}"
                    await self.session.commit()
                    return outbox, None

                except TmsTransientError as exc:
                    if exc.retryable:
                        logger.warning(
                            "Pre-write GET /shipments deferred on retryable transient read failure",
                            extra={
                                "extra_fields": {
                                    "awb": awb,
                                    "error_code": exc.error_code,
                                    "status_code": exc.status_code,
                                }
                            },
                        )
                        await self._defer_presend(
                            outbox=outbox,
                            awb=awb,
                            action_type=action_type,
                            op_identity=op_identity,
                            actor=actor,
                            event_type="TMS_PREWRITE_DEFERRED_TRANSIENT",
                            exc=exc,
                            rollback_attempt=False,
                        )
                        return outbox, None
                    outbox.status = OutboxStatus.NEEDS_HUMAN_REVIEW.value
                    outbox.last_http_status = exc.status_code
                    outbox.last_error = f"Pre-write shipment check failed: {exc}"
                    await self.session.commit()
                    return outbox, None

                except TmsError as exc:
                    if exc.retryable:
                        logger.warning(
                            "Pre-write GET /shipments deferred on retryable TMS error",
                            extra={"extra_fields": {"awb": awb, "error_code": exc.error_code}},
                        )
                        await self._defer_presend(
                            outbox=outbox,
                            awb=awb,
                            action_type=action_type,
                            op_identity=op_identity,
                            actor=actor,
                            event_type="TMS_PREWRITE_DEFERRED_TRANSIENT",
                            exc=exc,
                            rollback_attempt=False,
                        )
                        return outbox, None
                    logger.warning(
                        "Pre-write GET /shipments check failed; flagging for review",
                        extra={"extra_fields": {"awb": awb, "error": str(exc)}},
                    )
                    outbox.status = OutboxStatus.NEEDS_HUMAN_REVIEW.value
                    outbox.last_http_status = exc.status_code
                    outbox.last_error = f"Pre-write shipment check failed: {exc}"
                    await self.session.commit()
                    return outbox, None

            # Mark IN_FLIGHT and persist before sending external request
            outbox.status = OutboxStatus.IN_FLIGHT.value
            outbox.attempts += 1
            self.session.add(
                AuditLog(
                    entity_type="shipment",
                    entity_id=awb,
                    event_type="TMS_ACTION_SUBMITTED",
                    actor=actor,
                    metadata_json={
                        "action_type": action_type,
                        "ndr_id": ndr_id,
                        "idempotency_key": outbox.idempotency_key,
                    },
                )
            )
            await self.session.commit()

            try:
                tms_shipment = await self._send_to_tms(awb, action_type, payload, outbox.idempotency_key)
                outbox.status = OutboxStatus.SUCCEEDED.value
                outbox.last_http_status = 200
                outbox.last_error = None
                outbox.response_json = tms_shipment.model_dump()
                self._apply_shipment_projection(shipment, tms_shipment, action_type)
                if action_type == "opt-out":
                    await self._ensure_opt_out_row(awb, shipment, tms_synced=True)
                self.session.add(
                    AuditLog(
                        entity_type="shipment",
                        entity_id=awb,
                        event_type=f"TMS_WRITE_SUCCEEDED_{action_type.upper()}",
                        actor=actor,
                        metadata_json={"ndr_id": ndr_id, "idempotency_key": outbox.idempotency_key},
                    )
                )
                await self.session.commit()
                return outbox, tms_shipment

            except TmsValidationError as exc:
                outbox.status = OutboxStatus.FAILED_VALIDATION.value
                outbox.last_http_status = exc.status_code
                outbox.last_error = str(exc)
                self.session.add(
                    AuditLog(
                        entity_type="shipment",
                        entity_id=awb,
                        event_type="TMS_WRITE_VALIDATION_ERROR",
                        actor=actor,
                        metadata_json={"action_type": action_type, "error_code": exc.error_code},
                    )
                )
                await self.session.commit()
                raise

            except TmsAmbiguousWriteError as exc:
                logger.warning(
                    "Ambiguous TMS write failure; reconciling via GET /v1/shipments/{awb}",
                    extra={"extra_fields": {"awb": awb, "action_type": action_type}},
                )
                return await self._reconcile_ambiguous_write(
                    outbox=outbox,
                    shipment=shipment,
                    awb=awb,
                    ndr_id=ndr_id,
                    action_type=action_type,
                    payload=payload,
                    actor=actor,
                    original_error=str(exc),
                )

            except TmsAuthError as exc:
                outbox.status = OutboxStatus.NEEDS_HUMAN_REVIEW.value
                outbox.last_http_status = exc.status_code
                outbox.last_error = str(exc)
                self.session.add(
                    AuditLog(
                        entity_type="shipment",
                        entity_id=awb,
                        event_type="TMS_WRITE_AUTH_ERROR",
                        actor=actor,
                        metadata_json={"action_type": action_type, "error_code": exc.error_code},
                    )
                )
                await self.session.commit()
                return outbox, None

            except (TmsGatewayPreSendError, TmsRateLimitError) as exc:
                # Confirmed pre-send or ingress rate-limit rejection: zero upstream mutation.
                # Roll back speculative attempt counter so TMS mutation retry budget stays intact.
                await self._defer_presend(
                    outbox=outbox,
                    awb=awb,
                    action_type=action_type,
                    op_identity=op_identity,
                    actor=actor,
                    event_type="TMS_WRITE_DEFERRED_PRE_SEND",
                    exc=exc,
                    rollback_attempt=True,
                )
                return outbox, None

            except TmsTransientError as exc:
                outbox.status = OutboxStatus.NEEDS_HUMAN_REVIEW.value
                outbox.last_http_status = exc.status_code
                outbox.last_error = str(exc)
                self.session.add(
                    AuditLog(
                        entity_type="shipment",
                        entity_id=awb,
                        event_type="TMS_WRITE_TRANSIENT_HUMAN_REVIEW",
                        actor=actor,
                        metadata_json={"action_type": action_type, "error_code": exc.error_code},
                    )
                )
                await self.session.commit()
                return outbox, None

    async def _reconcile_ambiguous_write(
        self,
        *,
        outbox: TmsWriteOutbox,
        shipment: Shipment | None,
        awb: str,
        ndr_id: str | None,
        action_type: str,
        payload: dict[str, Any],
        actor: str,
        original_error: str,
    ) -> tuple[TmsWriteOutbox, TmsShipment | None]:
        try:
            reconciled = await self.tms_client.get_shipment(awb)
        except (TmsGatewayPreSendError, TmsRateLimitError, TmsTransientError) as get_exc:
            if (
                outbox.status == OutboxStatus.PENDING.value
                and outbox.attempts == 0
                and get_exc.retryable
            ):
                await self._defer_presend(
                    outbox=outbox,
                    awb=awb,
                    action_type=action_type,
                    op_identity=outbox.operation_identity,
                    actor=actor,
                    event_type=(
                        "TMS_PREWRITE_DEFERRED_TRANSIENT"
                        if isinstance(get_exc, TmsTransientError)
                        and not isinstance(get_exc, TmsGatewayPreSendError)
                        else "TMS_PREWRITE_DEFERRED_PRE_SEND"
                    ),
                    exc=get_exc,
                    rollback_attempt=False,
                )
                return outbox, None
            outbox.status = OutboxStatus.NEEDS_HUMAN_REVIEW.value
            outbox.last_http_status = get_exc.status_code
            outbox.last_error = f"{original_error}; reconciliation GET failed: {get_exc}"
            self.session.add(
                AuditLog(
                    entity_type="shipment",
                    entity_id=awb,
                    event_type="TMS_WRITE_AMBIGUOUS_HUMAN_REVIEW",
                    actor=actor,
                    metadata_json={"action_type": action_type},
                )
            )
            await self.session.commit()
            return outbox, None
        except TmsError as get_exc:
            outbox.status = OutboxStatus.NEEDS_HUMAN_REVIEW.value
            outbox.last_http_status = get_exc.status_code
            outbox.last_error = f"{original_error}; reconciliation GET failed: {get_exc}"
            self.session.add(
                AuditLog(
                    entity_type="shipment",
                    entity_id=awb,
                    event_type="TMS_WRITE_AMBIGUOUS_HUMAN_REVIEW",
                    actor=actor,
                    metadata_json={"action_type": action_type},
                )
            )
            await self.session.commit()
            return outbox, None

        if self._matches_intended_state(action_type, payload, reconciled):
            outbox.status = OutboxStatus.SUCCEEDED.value
            outbox.last_http_status = 200
            outbox.last_error = None
            outbox.response_json = reconciled.model_dump()
            self._apply_shipment_projection(shipment, reconciled, action_type)
            if action_type == "opt-out":
                await self._ensure_opt_out_row(awb, shipment, tms_synced=True)
            self.session.add(
                AuditLog(
                    entity_type="shipment",
                    entity_id=awb,
                    event_type="TMS_WRITE_RECONCILED_SUCCEEDED",
                    actor=actor,
                    metadata_json={"action_type": action_type, "idempotency_key": outbox.idempotency_key},
                )
            )
            await self.session.commit()
            return outbox, reconciled

        if action_type == "reattempt" and self._has_conflicting_reattempt(payload, reconciled):
            outbox.status = OutboxStatus.NEEDS_HUMAN_REVIEW.value
            outbox.last_error = "Conflicting reattempt detected during reconciliation"
            self._apply_shipment_projection(shipment, reconciled, action_type)
            await self.session.commit()
            return outbox, reconciled

        # Safe to retry ONCE with the EXACT SAME idempotency_key because TMS shows action did not land
        if reconciled.status == "NDR" and outbox.attempts < 2:
            outbox.attempts += 1
            await self.session.commit()
            try:
                retried = await self._send_to_tms(
                    awb, action_type, payload, outbox.idempotency_key
                )
                outbox.status = OutboxStatus.SUCCEEDED.value
                outbox.last_http_status = 200
                outbox.last_error = None
                outbox.response_json = retried.model_dump()
                self._apply_shipment_projection(shipment, retried, action_type)
                if action_type == "opt-out":
                    await self._ensure_opt_out_row(awb, shipment, tms_synced=True)
                await self.session.commit()
                return outbox, retried
            except (TmsGatewayPreSendError, TmsRateLimitError) as retry_exc:
                await self._defer_presend(
                    outbox=outbox,
                    awb=awb,
                    action_type=action_type,
                    op_identity=outbox.operation_identity,
                    actor=actor,
                    event_type="TMS_WRITE_DEFERRED_PRE_SEND",
                    exc=retry_exc,
                    rollback_attempt=True,
                )
                return outbox, None
            except TmsError as retry_exc:
                outbox.status = OutboxStatus.NEEDS_HUMAN_REVIEW.value
                outbox.last_http_status = retry_exc.status_code
                outbox.last_error = f"Safe same-key retry failed: {retry_exc}"
                await self.session.commit()
                return outbox, None

        outbox.status = OutboxStatus.NEEDS_HUMAN_REVIEW.value
        outbox.last_error = f"{original_error}; state remained ambiguous after reconciliation"
        self.session.add(
            AuditLog(
                entity_type="shipment",
                entity_id=awb,
                event_type="TMS_WRITE_FLAGGED_HUMAN_REVIEW",
                actor=actor,
                metadata_json={"action_type": action_type},
            )
        )
        await self.session.commit()
        return outbox, None

    async def _ensure_opt_out_row(
        self, awb: str, shipment: Shipment | None, *, tms_synced: bool
    ) -> None:
        existing = await self.session.execute(select(OptOut).where(OptOut.awb == awb))
        row = existing.scalar_one_or_none()
        if row is None:
            row = OptOut(
                awb=awb,
                phone_hash=shipment.customer_phone_hash if shipment else None,
                source="CUSTOMER_STOP",
                tms_synced=tms_synced,
            )
            self.session.add(row)
        else:
            row.tms_synced = row.tms_synced or tms_synced

    async def reconcile_pending_outbox(
        self,
        *,
        respect_backoff: bool = False,
        min_inflight_age_seconds: int = 0,
    ) -> int:
        """
        Startup/periodic recovery sweep for outbox rows left PENDING or IN_FLIGHT across
        crashes, restarts, or deferred pre-send failures, plus ACTION_PENDING conversations
        whose outbox write already completed.

        Args:
            respect_backoff: When True (periodic worker mode), skip PENDING rows whose
                ``next_retry_at`` is still in the future, and skip IN_FLIGHT rows newer
                than ``min_inflight_age_seconds``.
            min_inflight_age_seconds: Minimum age before recovering an IN_FLIGHT row when
                ``respect_backoff`` is enabled, preventing races with active mutations.
        """
        from app.models.conversation import Conversation, ConversationState
        from app.models.ndr_event import NdrEvent

        now = utc_now()
        if respect_backoff:
            stale_cutoff = now - timedelta(seconds=min_inflight_age_seconds)
            status_filter = or_(
                and_(
                    TmsWriteOutbox.status == OutboxStatus.PENDING.value,
                    or_(
                        TmsWriteOutbox.next_retry_at.is_(None),
                        TmsWriteOutbox.next_retry_at <= now,
                    ),
                ),
                and_(
                    TmsWriteOutbox.status == OutboxStatus.IN_FLIGHT.value,
                    TmsWriteOutbox.updated_at <= stale_cutoff,
                ),
            )
        else:
            status_filter = TmsWriteOutbox.status.in_(
                [OutboxStatus.PENDING.value, OutboxStatus.IN_FLIGHT.value]
            )

        candidate_ids = (
            await self.session.execute(
                select(TmsWriteOutbox.id)
                .where(status_filter)
                .order_by(TmsWriteOutbox.created_at.asc())
            )
        ).scalars().all()

        bind = self.session.get_bind()
        is_postgres = bind is not None and bind.dialect.name != "sqlite"

        reconciled_count = 0
        for row_id in candidate_ids:
            row_stmt = select(TmsWriteOutbox).where(TmsWriteOutbox.id == row_id)
            if is_postgres:
                row_stmt = row_stmt.with_for_update(skip_locked=True)
            ob = (await self.session.execute(row_stmt)).scalar_one_or_none()
            if ob is None:
                continue
            if ob.status not in {OutboxStatus.PENDING.value, OutboxStatus.IN_FLIGHT.value}:
                continue
            if respect_backoff and ob.status == OutboxStatus.PENDING.value and ob.next_retry_at is not None:
                retry_at = ob.next_retry_at
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                if retry_at > utc_now():
                    continue
            async with _AWB_LOCKS[ob.awb]:
                shipment = await self._lock_shipment(ob.awb)
                await self._reconcile_ambiguous_write(
                    outbox=ob,
                    shipment=shipment,
                    awb=ob.awb,
                    ndr_id=ob.ndr_id,
                    action_type=ob.action_type,
                    payload=dict(ob.payload_json or {}),
                    actor="RECOVERY_WORKER",
                    original_error=(
                        "Periodic retry/reconciliation sweep for deferred/pending outbox entry"
                        if respect_backoff
                        else "Recovered pending/in-flight outbox entry after restart"
                    ),
                )
                reconciled_count += 1

        # Sync any conversations stuck in ACTION_PENDING when their outbox already finalized
        stuck_convs = (
            await self.session.execute(
                select(Conversation).where(
                    Conversation.state == ConversationState.ACTION_PENDING.value
                )
            )
        ).scalars().all()
        for conv in stuck_convs:
            latest_ob = (
                await self.session.execute(
                    select(TmsWriteOutbox)
                    .where(TmsWriteOutbox.conversation_id == conv.id)
                    .order_by(TmsWriteOutbox.updated_at.desc())
                )
            ).scalars().first()
            if latest_ob is None:
                continue
            if latest_ob.status == OutboxStatus.SUCCEEDED.value:
                conv.state = ConversationState.RESOLVED.value
                conv.resolution_action = (
                    "address_update"
                    if latest_ob.action_type == "address"
                    else ("prepaid" if latest_ob.action_type == "payment-mode" else latest_ob.action_type)
                )
                conv.resolved_at = conv.resolved_at or utc_now()
                if latest_ob.action_type in {"reattempt", "rto"} and conv.ndr_id:
                    ndr = await self.session.get(NdrEvent, conv.ndr_id)
                    if ndr is not None:
                        ndr.tms_ndr_status = "closed"
                reconciled_count += 1
            elif latest_ob.status == OutboxStatus.NEEDS_HUMAN_REVIEW.value:
                conv.state = ConversationState.HUMAN_HANDOFF.value
                reconciled_count += 1

        if reconciled_count:
            await self.session.commit()
        return reconciled_count
