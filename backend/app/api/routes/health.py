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
        "tms_gateway_mode": settings.tms_gateway_mode,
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
    gateway_status = "not_used"
    gateway_ok = True
    tms_status = "unknown"

    try:
        await session.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False

    if settings.tms_gateway_mode == "rust":
        gateway_ok = False
        try:
            async with httpx.AsyncClient(
                base_url=settings.tms_gateway_url.rstrip("/"), timeout=2.5
            ) as client:
                r = await client.get("/readyz")
                if r.status_code == 200:
                    gateway_ok = True
                    gateway_status = "ok"
                    try:
                        payload = r.json()
                        tms_status = str(payload.get("upstream_tms_status", "unknown"))
                    except Exception:
                        tms_status = "unknown"
                else:
                    gateway_status = "draining"
        except Exception:
            gateway_status = "unreachable"
    else:
        try:
            async with httpx.AsyncClient(
                base_url=settings.tms_base_url.rstrip("/"), timeout=2.5
            ) as client:
                r = await client.get("/")
                tms_status = "ok" if r.status_code < 500 else "degraded"
        except Exception:
            tms_status = "unreachable"

    # Python readiness depends on PostgreSQL and (when enabled) the local Rust gateway process,
    # NEVER failing with 503 solely due to a temporary upstream TMS blip.
    ready = db_ok and gateway_ok
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return {
        "status": "ready" if ready else "degraded",
        "database": "ok" if db_ok else "error",
        "tms_gateway_mode": settings.tms_gateway_mode,
        "tms_gateway": gateway_status,
        "tms": tms_status,
        "tms_api_key_configured": bool(settings.tms_api_key),
    }
