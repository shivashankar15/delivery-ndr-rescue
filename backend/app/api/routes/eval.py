import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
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
from app.schemas.eval import (
    EvalMessageItem,
    EvalStartConversationRequest,
    EvalStartConversationResponse,
    EvalTurnRequest,
    EvalTurnResponse,
)

router = APIRouter(prefix="/api/eval", tags=["evaluation"])


def _get_rate_limiter_for_key(request: Request, api_key: str) -> PriorityRateLimiter:
    limiters: dict[str, PriorityRateLimiter] = request.app.state.tms_rate_limiters
    if api_key not in limiters:
        settings = getattr(request.app.state, "settings", None) or get_settings()
        limiters[api_key] = PriorityRateLimiter(
            rate_per_minute=settings.tms_rate_limit_per_minute
        )
    return limiters[api_key]


@router.post("/conversations", response_model=EvalStartConversationResponse)
async def start_eval_conversation(
    payload: EvalStartConversationRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> EvalStartConversationResponse:
    poller = getattr(request.app.state, "ndr_poller", None)
    if poller is not None:
        poller.mark_high_priority_active(True)

    settings = getattr(request.app.state, "settings", None) or get_settings()
    limiter = _get_rate_limiter_for_key(request, payload.tms_api_key)
    client_override = getattr(request.app.state, "eval_tms_client_factory", None)
    tms_client = (
        client_override(payload.tms_api_key, limiter)
        if client_override is not None
        else build_tms_client(payload.tms_api_key, rate_limiter=limiter, settings=settings)
    )

    try:
        orchestrator = ConversationOrchestrator(session, tms_client)
        conv, messages = await orchestrator.start_eval_conversation(payload.awb)
        request.app.state.eval_tms_keys[str(conv.id)] = payload.tms_api_key
        return EvalStartConversationResponse(
            conversation_id=conv.id,
            messages=[EvalMessageItem(text=m) for m in messages],
        )
    except NdrNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except TmsError as exc:
        raise HTTPException(
            status_code=exc.status_code or status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    finally:
        if poller is not None:
            poller.mark_high_priority_active(False)
        await tms_client.close()


@router.post("/conversations/{conversation_id}/messages", response_model=EvalTurnResponse)
async def post_eval_message(
    conversation_id: uuid.UUID,
    payload: EvalTurnRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> EvalTurnResponse:
    settings = getattr(request.app.state, "settings", None) or get_settings()
    tms_key = request.app.state.eval_tms_keys.get(str(conversation_id)) or settings.tms_api_key
    if not tms_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No TMS API key associated with this evaluation conversation",
        )

    poller = getattr(request.app.state, "ndr_poller", None)
    if poller is not None:
        poller.mark_high_priority_active(True)

    limiter = _get_rate_limiter_for_key(request, tms_key)
    client_override = getattr(request.app.state, "eval_tms_client_factory", None)
    tms_client = (
        client_override(tms_key, limiter)
        if client_override is not None
        else build_tms_client(tms_key, rate_limiter=limiter, settings=settings)
    )

    try:
        orchestrator = ConversationOrchestrator(session, tms_client)
        replies = await orchestrator.handle_customer_turn(conversation_id, payload.text)
        return EvalTurnResponse(messages=[EvalMessageItem(text=m) for m in replies])
    except ConversationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except TmsError as exc:
        raise HTTPException(
            status_code=exc.status_code or status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    finally:
        if poller is not None:
            poller.mark_high_priority_active(False)
        await tms_client.close()
