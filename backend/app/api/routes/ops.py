import hmac
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.orchestrator import (
    ConversationNotFoundError,
    ConversationOrchestrator,
    NdrNotFoundError,
)
from app.core.config import get_settings
from app.db.session import get_db_session
from app.integrations.rust_gateway_client import build_tms_client
from app.integrations.tms_client import PriorityRateLimiter, TmsError
from app.models import Conversation, Message, NdrEvent, Shipment
from app.schemas.ops import (
    BrandConfigResponse,
    BrandConfigUpdateRequest,
    ChatStartRequest,
    ChatStartResponse,
    ChatTurnRequest,
    ChatTurnResponse,
    ConversationDetailResponse,
    MessageResponse,
    OperatorMessageRequest,
    OpsMetricsResponse,
    PaginatedConversationsResponse,
    PaginatedShipmentsResponse,
    ReleaseRequest,
    ShipmentDetailResponse,
    ShipmentTimelineResponse,
    TakeoverRequest,
)
from app.services.brand_service import BrandService
from app.services.metrics_service import MetricsService
from app.services.ops_service import OpsConflictError, OpsNotFoundError, OpsService
from app.services.timeline_service import TimelineService

def verify_ops_auth(
    request: Request,
    authorization: str | None = Header(default=None),
    x_ops_key: str | None = Header(default=None),
) -> None:
    """Enforce Ops API key authentication whenever OPS_API_KEY is configured."""
    settings = getattr(request.app.state, "settings", None) or get_settings()
    expected = settings.ops_api_key
    if not expected:
        return
    token = x_ops_key
    if not token and authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if not token or not hmac.compare_digest(token, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing Ops API credentials",
        )


router = APIRouter(
    prefix="/api/ops",
    tags=["operations"],
    dependencies=[Depends(verify_ops_auth)],
)


def _get_limiter(request: Request, api_key: str) -> PriorityRateLimiter:
    limiters: dict[str, PriorityRateLimiter] = request.app.state.tms_rate_limiters
    if api_key not in limiters:
        settings = getattr(request.app.state, "settings", None) or get_settings()
        limiters[api_key] = PriorityRateLimiter(
            rate_per_minute=settings.tms_rate_limit_per_minute
        )
    return limiters[api_key]


@router.get("/metrics", response_model=OpsMetricsResponse)
async def get_ops_metrics(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> OpsMetricsResponse:
    settings = getattr(request.app.state, "settings", None) or get_settings()
    return await MetricsService(session, settings=settings).compute_metrics()


@router.get("/shipments", response_model=PaginatedShipmentsResponse)
async def list_ops_shipments(
    search_awb: str | None = Query(default=None),
    reason_code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    brand: str | None = Query(default=None),
    language: str | None = Query(default=None),
    city: str | None = Query(default=None),
    payment_mode: str | None = Query(default=None),
    ownership: str | None = Query(default=None),
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    sort_by: str = Query(default="last_activity_at"),
    sort_dir: str = Query(default="desc"),
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=20, ge=1, le=100),
    session: AsyncSession = Depends(get_db_session),
) -> PaginatedShipmentsResponse:
    return await OpsService(session).list_shipments(
        search_awb=search_awb,
        reason_code=reason_code,
        state=state,
        brand=brand,
        language=language,
        city=city,
        payment_mode=payment_mode,
        ownership=ownership,
        date_from=date_from,
        date_to=date_to,
        sort_by=sort_by,
        sort_dir=sort_dir,
        page=page,
        per_page=per_page,
    )


@router.get("/shipments/{awb}", response_model=ShipmentDetailResponse)
async def get_ops_shipment(
    awb: str, session: AsyncSession = Depends(get_db_session)
) -> ShipmentDetailResponse:
    try:
        return await OpsService(session).get_shipment_detail(awb)
    except OpsNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/shipments/{awb}/timeline", response_model=ShipmentTimelineResponse)
async def get_ops_shipment_timeline(
    awb: str, session: AsyncSession = Depends(get_db_session)
) -> ShipmentTimelineResponse:
    entries = await TimelineService(session).get_shipment_timeline(awb)
    if entries is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"Shipment {awb} not found"
        )
    return ShipmentTimelineResponse(awb=awb, entries=entries)


@router.get("/conversations", response_model=PaginatedConversationsResponse)
async def list_ops_conversations(
    state: str | None = Query(default=None),
    human_takeover: bool | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=20, ge=1, le=100),
    session: AsyncSession = Depends(get_db_session),
) -> PaginatedConversationsResponse:
    return await OpsService(session).list_conversations(
        state=state, human_takeover=human_takeover, page=page, per_page=per_page
    )


@router.get("/conversations/{conversation_id}", response_model=ConversationDetailResponse)
async def get_ops_conversation(
    conversation_id: uuid.UUID, session: AsyncSession = Depends(get_db_session)
) -> ConversationDetailResponse:
    try:
        return await OpsService(session).get_conversation_detail(conversation_id)
    except OpsNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post(
    "/conversations/{conversation_id}/takeover",
    response_model=ConversationDetailResponse,
)
async def takeover_conversation(
    conversation_id: uuid.UUID,
    payload: TakeoverRequest,
    session: AsyncSession = Depends(get_db_session),
) -> ConversationDetailResponse:
    try:
        return await OpsService(session).takeover_conversation(
            conversation_id, payload.operator_id
        )
    except OpsNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except OpsConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post(
    "/conversations/{conversation_id}/release",
    response_model=ConversationDetailResponse,
)
async def release_conversation(
    conversation_id: uuid.UUID,
    payload: ReleaseRequest,
    session: AsyncSession = Depends(get_db_session),
) -> ConversationDetailResponse:
    try:
        return await OpsService(session).release_conversation(
            conversation_id, payload.operator_id
        )
    except OpsNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post(
    "/conversations/{conversation_id}/messages",
    response_model=ConversationDetailResponse,
)
async def send_operator_message(
    conversation_id: uuid.UUID,
    payload: OperatorMessageRequest,
    session: AsyncSession = Depends(get_db_session),
) -> ConversationDetailResponse:
    try:
        return await OpsService(session).send_operator_message(
            conversation_id, payload.operator_id, payload.text
        )
    except OpsNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except OpsConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.get("/brands", response_model=list[BrandConfigResponse])
async def list_brands(
    session: AsyncSession = Depends(get_db_session),
) -> list[BrandConfigResponse]:
    return await BrandService(session).list_brands()


@router.put("/brands/{brand_name}", response_model=BrandConfigResponse)
async def update_brand_config(
    brand_name: str,
    payload: BrandConfigUpdateRequest,
    session: AsyncSession = Depends(get_db_session),
) -> BrandConfigResponse:
    return await BrandService(session).upsert_brand(brand_name, payload)


@router.post("/chat/start", response_model=ChatStartResponse)
async def start_customer_web_chat(
    payload: ChatStartRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> ChatStartResponse:
    settings = getattr(request.app.state, "settings", None) or get_settings()
    tms_key = payload.tms_api_key or settings.tms_api_key
    if not tms_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="TMS_API_KEY is not configured on the server and no tms_api_key was supplied",
        )

    limiter = _get_limiter(request, tms_key)
    client_override = getattr(request.app.state, "eval_tms_client_factory", None)
    tms_client = (
        client_override(tms_key, limiter)
        if client_override is not None
        else build_tms_client(tms_key, rate_limiter=limiter, settings=settings)
    )
    try:
        orch = ConversationOrchestrator(session, tms_client)
        conv, _ = await orch.start_eval_conversation(payload.awb)
        request.app.state.eval_tms_keys[str(conv.id)] = tms_key

        shp = await session.get(Shipment, conv.awb)
        ndr = await session.get(NdrEvent, conv.ndr_id)
        msgs = (
            await session.execute(
                select(Message)
                .where(Message.conversation_id == conv.id)
                .order_by(Message.turn_index, Message.created_at)
            )
        ).scalars().all()
        return ChatStartResponse(
            conversation_id=conv.id,
            awb=conv.awb,
            brand=shp.brand if shp else "",
            reason_code=ndr.reason_code if ndr else "",
            state=conv.state,
            detected_language=conv.detected_language,
            human_takeover=conv.human_takeover,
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
        )
    except NdrNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except TmsError as exc:
        raise HTTPException(
            status_code=exc.status_code or status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    finally:
        await tms_client.close()


@router.post("/chat/{conversation_id}/messages", response_model=ChatTurnResponse)
async def send_customer_web_chat_message(
    conversation_id: uuid.UUID,
    payload: ChatTurnRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> ChatTurnResponse:
    settings = getattr(request.app.state, "settings", None) or get_settings()
    tms_key = request.app.state.eval_tms_keys.get(str(conversation_id)) or settings.tms_api_key
    if not tms_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No TMS API key associated with this chat session",
        )

    limiter = _get_limiter(request, tms_key)
    client_override = getattr(request.app.state, "eval_tms_client_factory", None)
    tms_client = (
        client_override(tms_key, limiter)
        if client_override is not None
        else build_tms_client(tms_key, rate_limiter=limiter, settings=settings)
    )
    try:
        orch = ConversationOrchestrator(session, tms_client)
        replies = await orch.handle_customer_turn(conversation_id, payload.text)
        conv = await session.get(Conversation, conversation_id)
        msgs = (
            (
                await session.execute(
                    select(Message)
                    .where(Message.conversation_id == conversation_id, Message.sender == "AI")
                    .order_by(Message.turn_index.desc(), Message.created_at.desc())
                    .limit(len(replies))
                )
            )
            .scalars()
            .all()
            if replies
            else []
        )
        msgs_sorted = list(reversed(msgs))
        return ChatTurnResponse(
            state=conv.state if conv else "UNKNOWN",
            detected_language=conv.detected_language if conv else "en",
            human_takeover=conv.human_takeover if conv else False,
            replies=[
                MessageResponse(
                    id=m.id,
                    sender=m.sender,
                    content=m.content,
                    language=m.language,
                    turn_index=m.turn_index,
                    created_at=m.created_at,
                )
                for m in msgs_sorted
            ],
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except TmsError as exc:
        raise HTTPException(
            status_code=exc.status_code or status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    finally:
        await tms_client.close()
