import hmac

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.orchestrator import ConversationOrchestrator
from app.core.config import get_settings
from app.core.rate_limit import SlidingWindowRateLimiter
from app.db.session import get_db_session
from app.integrations.rust_gateway_client import build_tms_client
from app.integrations.tms_client import PriorityRateLimiter
from app.models.audit_log import AuditLog
from app.models.conversation import Conversation
from app.schemas.tms import TmsNdrEvent

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])


class TmsWebhookResponse(BaseModel):
    accepted: bool
    ndr_id: str
    awb: str
    is_new_ndr: bool
    should_contact: bool
    skip_reason: str | None = None
    conversation_id: str | None = None


def _get_webhook_limiter(request: Request, limit_per_minute: int) -> SlidingWindowRateLimiter:
    limiter = getattr(request.app.state, "webhook_rate_limiter", None)
    if limiter is None or limiter.limit_per_minute != limit_per_minute:
        limiter = SlidingWindowRateLimiter(limit_per_minute=limit_per_minute)
        request.app.state.webhook_rate_limiter = limiter
    return limiter


@router.post("/tms/ndr", response_model=TmsWebhookResponse)
async def receive_tms_ndr_webhook(
    event: TmsNdrEvent,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> TmsWebhookResponse:
    """
    Idempotent TMS NDR webhook ingestion endpoint.
    Verifies shared secret (`X-Webhook-Secret`), prevents duplicate NDR ingestion
    and opted-out re-contact, and optionally starts customer outreach.
    """
    settings = getattr(request.app.state, "settings", None) or get_settings()
    if not settings.tms_webhook_enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Webhooks disabled")

    expected_secret = settings.tms_webhook_secret.strip()
    supplied_secret = request.headers.get("X-Webhook-Secret", "").strip()
    if settings.app_env.lower() == "production" and not expected_secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Webhook secret not configured",
        )
    if expected_secret and not hmac.compare_digest(supplied_secret, expected_secret):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid webhook secret",
        )

    client_ip = request.client.host if request.client else "unknown"
    rate_limiter = _get_webhook_limiter(request, settings.public_rate_limit_per_minute)
    allowed, retry_after = await rate_limiter.allow(f"webhook:{client_ip}")
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many webhook requests",
            headers={"Retry-After": str(retry_after)},
        )

    from app.services.ndr_ingestion import NdrIngestionService

    ingestion = await NdrIngestionService(session).ingest_event(event)
    session.add(
        AuditLog(
            entity_type="shipment",
            entity_id=event.awb,
            event_type="WEBHOOK_NDR_RECEIVED",
            actor="TMS_WEBHOOK",
            metadata_json={
                "ndr_id": event.ndr_id,
                "is_new_ndr": ingestion.is_new_ndr,
                "should_contact": ingestion.should_contact,
                "skip_reason": ingestion.skip_reason,
            },
        )
    )
    await session.commit()

    conv_id: str | None = None
    existing_conv = (
        await session.execute(select(Conversation).where(Conversation.ndr_id == event.ndr_id))
    ).scalar_one_or_none()
    if existing_conv is not None:
        conv_id = str(existing_conv.id)
    elif settings.ndr_auto_outreach_enabled and ingestion.is_new_ndr and ingestion.should_contact:
        tms_key = settings.tms_api_key or "webhook-local-noop"
        limiter = request.app.state.tms_rate_limiters.setdefault(
            tms_key, PriorityRateLimiter(rate_per_minute=settings.tms_rate_limit_per_minute)
        )
        client_override = getattr(request.app.state, "eval_tms_client_factory", None)
        tms_client = (
            client_override(tms_key, limiter)
            if client_override is not None
            else build_tms_client(tms_key, rate_limiter=limiter, settings=settings)
        )
        try:
            conv, _ = await ConversationOrchestrator(session, tms_client).initiate_outreach_for_ndr(
                event
            )
            conv_id = str(conv.id)
        finally:
            await tms_client.close()

    return TmsWebhookResponse(
        accepted=True,
        ndr_id=event.ndr_id,
        awb=event.awb,
        is_new_ndr=ingestion.is_new_ndr,
        should_contact=ingestion.should_contact,
        skip_reason=ingestion.skip_reason,
        conversation_id=conv_id,
    )
