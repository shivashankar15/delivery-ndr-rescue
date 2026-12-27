import httpx
from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.session import get_db_session

router = APIRouter(tags=["health"])


@router.get("/healthz")
async def healthz(
    request: Request, session: AsyncSession = Depends(get_db_session)
) -> dict[str, object]:
    settings = getattr(request.app.state, "settings", None) or get_settings()
    await session.execute(text("SELECT 1"))
    return {
        "status": "ok",
        "database": "ok",
        "eval_endpoints_enabled": settings.eval_endpoints_enabled,
    }


@router.get("/readyz")
async def readyz(
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, object]:
    settings = getattr(request.app.state, "settings", None) or get_settings()
    db_ok = False
    tms_ok = False

    try:
        await session.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False

    try:
        async with httpx.AsyncClient(
            base_url=settings.tms_base_url.rstrip("/"), timeout=5.0
        ) as client:
            r = await client.get("/")
            tms_ok = r.status_code < 500
    except Exception:
        tms_ok = False

    if not db_ok or not tms_ok:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return {
        "status": "ready" if (db_ok and tms_ok) else "degraded",
        "database": "ok" if db_ok else "error",
        "tms": "ok" if tms_ok else "unreachable",
        "tms_api_key_configured": bool(settings.tms_api_key),
    }
