import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.orchestrator import (
    ConversationNotFoundError,
    ConversationOrchestrator,
    NdrNotFoundError,
)
from app.core.config import get_settings
from app.core.rate_limit import SlidingWindowRateLimiter
from app.db.session import get_db_session
from app.integrations.rust_gateway_client import build_tms_client
from app.integrations.tms_client import PriorityRateLimiter, TmsError
from app.models.conversation import Conversation
from app.models.message import Message
from app.models.ndr_event import NdrEvent
from app.models.shipment import Shipment
from app.schemas.ops import ChatStartRequest, ChatStartResponse, ChatTurnRequest, ChatTurnResponse, MessageResponse

router = APIRouter(prefix="/api/chat", tags=["customer-chat"])


def _get_tms_limiter(request: Request, tms_api_key: str) -> PriorityRateLimiter:
    limiters: dict[str, PriorityRateLimiter] = request.app.state.tms_rate_limiters
    if tms_api_key not in limiters:
        settings = getattr(request.app.state, "settings", None) or get_settings()
        limiters[tms_api_key] = PriorityRateLimiter(
            rate_per_minute=settings.tms_rate_limit_per_minute
        )
    return limiters[tms_api_key]


async def _enforce_chat_rate_limit(request: Request) -> None:
    settings = getattr(request.app.state, "settings", None) or get_settings()
    limiter = getattr(request.app.state, "chat_rate_limiter", None)
    if limiter is None or limiter.limit_per_minute != settings.public_rate_limit_per_minute:
        limiter = SlidingWindowRateLimiter(limit_per_minute=settings.public_rate_limit_per_minute)
        request.app.state.chat_rate_limiter = limiter
    client_ip = request.client.host if request.client else "unknown"
    allowed, retry_after = await limiter.allow(f"chat:{client_ip}")
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many chat requests, please wait before retrying.",
            headers={"Retry-After": str(retry_after)},
        )


def _to_chat_response(
    conv: Conversation,
    shp: Shipment | None,
    ndr: NdrEvent | None,
    msgs: list[Message],
) -> ChatStartResponse:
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


@router.post("/start", response_model=ChatStartResponse)
async def start_public_customer_chat(
    payload: ChatStartRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> ChatStartResponse:
    """
    Public customer-facing web chat entrypoint (decoupled from admin OPS_API_KEY).
    Rate-limited per client IP and delegates safely to ConversationOrchestrator.
    """
    await _enforce_chat_rate_limit(request)
    settings = getattr(request.app.state, "settings", None) or get_settings()
    tms_key = settings.tms_api_key
    if not tms_key and settings.app_env.lower() != "production":
        tms_key = payload.tms_api_key or ""
    if not tms_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="TMS_API_KEY is not configured for customer chat",
        )

    limiter = _get_tms_limiter(request, tms_key)
    client_override = getattr(request.app.state, "eval_tms_client_factory", None)
    tms_client = (
        client_override(tms_key, limiter)
        if client_override is not None
        else build_tms_client(tms_key, rate_limiter=limiter, settings=settings)
    )
    try:
        orch = ConversationOrchestrator(session, tms_client)
        conv, _ = await orch.start_eval_conversation(payload.awb)
        if settings.app_env.lower() != "production" and payload.tms_api_key:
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
        return _to_chat_response(conv, shp, ndr, list(msgs))
    except NdrNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except TmsError as exc:
        raise HTTPException(
            status_code=exc.status_code or status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    finally:
        await tms_client.close()


@router.get("/{conversation_id}", response_model=ChatStartResponse)
async def get_public_customer_chat(
    conversation_id: uuid.UUID,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> ChatStartResponse:
    await _enforce_chat_rate_limit(request)
    conv = await session.get(Conversation, conversation_id)
    if conv is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    shp = await session.get(Shipment, conv.awb)
    ndr = await session.get(NdrEvent, conv.ndr_id)
    msgs = (
        await session.execute(
            select(Message)
            .where(Message.conversation_id == conv.id)
            .order_by(Message.turn_index, Message.created_at)
        )
    ).scalars().all()
    return _to_chat_response(conv, shp, ndr, list(msgs))


@router.post("/{conversation_id}/messages", response_model=ChatTurnResponse)
async def send_public_customer_chat_message(
    conversation_id: uuid.UUID,
    payload: ChatTurnRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> ChatTurnResponse:
    await _enforce_chat_rate_limit(request)
    settings = getattr(request.app.state, "settings", None) or get_settings()
    tms_key = settings.tms_api_key
    if not tms_key and settings.app_env.lower() != "production":
        tms_key = request.app.state.eval_tms_keys.get(str(conversation_id)) or ""
    if not tms_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No TMS API key associated with this chat session",
        )

    limiter = _get_tms_limiter(request, tms_key)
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
