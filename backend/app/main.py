import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import chat as chat_routes
from app.api.routes import eval as eval_routes
from app.api.routes import health as health_routes
from app.api.routes import ops as ops_routes
from app.api.routes import webhooks as webhook_routes
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, get_logger
from app.db.session import AsyncSessionLocal, create_engine_and_sessionmaker
from app.integrations.rust_gateway_client import build_tms_client, check_gateway_ready
from app.integrations.tms_client import PriorityRateLimiter, TmsGatewayPort
from app.services.outbox_service import OutboxService
from app.workers.ndr_poller import NdrPoller
from app.workers.outbox_worker import OutboxRetryWorker
from app.workers.reminder_worker import ReminderWorker

logger = get_logger(__name__)


def create_app(custom_settings: Settings | None = None) -> FastAPI:
    settings = custom_settings or get_settings()
    settings.validate_production_safety()
    configure_logging(settings.log_level)

    _, app_session_factory = create_engine_and_sessionmaker(settings.database_url)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.tms_rate_limiters = {}
        app.state.eval_tms_keys = {}
        app.state.ndr_poller = None
        app.state.reminder_worker = None
        app.state.outbox_worker = None
        app.state.startup_recovery_done = False
        app.state.recovery_runs = 0

        poller_task: asyncio.Task[None] | None = None
        reminder_task: asyncio.Task[None] | None = None
        outbox_task: asyncio.Task[None] | None = None
        recovery_task: asyncio.Task[None] | None = None
        poller_client: TmsGatewayPort | None = None
        outbox_client: TmsGatewayPort | None = None
        recovery_stop_event = asyncio.Event()
        recovery_lock = asyncio.Lock()

        async def _gateway_ready() -> bool:
            if settings.tms_gateway_mode != "rust":
                return True
            return await check_gateway_ready(
                settings.tms_gateway_url,
                timeout_seconds=settings.tms_gateway_connect_timeout_seconds,
            )

        async def _run_startup_recovery() -> None:
            if not settings.tms_api_key:
                return
            async with recovery_lock:
                if app.state.startup_recovery_done:
                    return
                if settings.tms_gateway_mode == "rust" and not await _gateway_ready():
                    return
                limiter = app.state.tms_rate_limiters[settings.tms_api_key]
                recovery_client = build_tms_client(
                    settings.tms_api_key, rate_limiter=limiter, settings=settings
                )
                try:
                    async with (
                        app_session_factory if custom_settings is not None else AsyncSessionLocal
                    )() as rec_session:
                        recovered = await OutboxService(
                            rec_session, recovery_client
                        ).reconcile_pending_outbox()
                        app.state.startup_recovery_done = True
                        app.state.recovery_runs += 1
                        if recovered:
                            logger.info(
                                "Startup outbox recovery reconciled items",
                                extra={"extra_fields": {"count": recovered}},
                            )
                except Exception as exc:
                    logger.warning(
                        "Startup outbox recovery deferred",
                        extra={"extra_fields": {"error_type": type(exc).__name__}},
                    )
                finally:
                    await recovery_client.close()

        async def _wait_and_recover_loop() -> None:
            retry_interval = getattr(app.state, "recovery_poll_interval_seconds", None)
            if not isinstance(retry_interval, (int, float)) or retry_interval <= 0:
                retry_interval = (
                    0.2
                    if settings.app_env.lower() == "test"
                    else min(2.0, float(settings.ndr_poll_interval_seconds))
                )
            while not recovery_stop_event.is_set() and not app.state.startup_recovery_done:
                if await _gateway_ready():
                    await _run_startup_recovery()
                    if app.state.startup_recovery_done:
                        break
                try:
                    await asyncio.wait_for(
                        recovery_stop_event.wait(), timeout=float(retry_interval)
                    )
                except asyncio.TimeoutError:
                    continue

        if settings.tms_api_key:
            limiter = PriorityRateLimiter(rate_per_minute=settings.tms_rate_limit_per_minute)
            app.state.tms_rate_limiters[settings.tms_api_key] = limiter
            if await _gateway_ready():
                await _run_startup_recovery()
            else:
                logger.info(
                    "Rust TMS gateway not ready during backend startup; launching deferred recovery task"
                )
            if not app.state.startup_recovery_done and not recovery_stop_event.is_set():
                recovery_task = asyncio.create_task(_wait_and_recover_loop())

        if settings.ndr_poller_enabled and settings.tms_api_key:
            limiter = app.state.tms_rate_limiters[settings.tms_api_key]
            poller_client = build_tms_client(
                settings.tms_api_key, rate_limiter=limiter, settings=settings
            )
            poller = NdrPoller(
                app_session_factory if custom_settings is not None else AsyncSessionLocal,
                poller_client,
                poll_interval_seconds=settings.ndr_poll_interval_seconds,
                readiness_check=_gateway_ready if settings.tms_gateway_mode == "rust" else None,
                on_gateway_ready=_run_startup_recovery
                if settings.tms_gateway_mode == "rust"
                else None,
                auto_outreach_enabled=settings.ndr_auto_outreach_enabled,
            )
            app.state.ndr_poller = poller
            poller_task = asyncio.create_task(poller.run_forever())

        if settings.reminder_worker_enabled:
            reminder_worker = ReminderWorker(
                app_session_factory if custom_settings is not None else AsyncSessionLocal,
                reminder_after_seconds=settings.reminder_after_seconds,
                poll_interval_seconds=settings.reminder_poll_interval_seconds,
            )
            app.state.reminder_worker = reminder_worker
            reminder_task = asyncio.create_task(reminder_worker.run_forever())

        if settings.outbox_worker_enabled and settings.tms_api_key:
            limiter = app.state.tms_rate_limiters[settings.tms_api_key]
            outbox_client = build_tms_client(
                settings.tms_api_key, rate_limiter=limiter, settings=settings
            )
            outbox_worker = OutboxRetryWorker(
                app_session_factory if custom_settings is not None else AsyncSessionLocal,
                outbox_client,
                poll_interval_seconds=settings.outbox_poll_interval_seconds,
                min_inflight_age_seconds=settings.outbox_inflight_stale_seconds,
                readiness_check=_gateway_ready if settings.tms_gateway_mode == "rust" else None,
            )
            app.state.outbox_worker = outbox_worker
            outbox_task = asyncio.create_task(outbox_worker.run_forever())

        try:
            yield
        finally:
            recovery_stop_event.set()
            if app.state.ndr_poller is not None:
                app.state.ndr_poller.request_stop()
            if app.state.reminder_worker is not None:
                app.state.reminder_worker.request_stop()
            if app.state.outbox_worker is not None:
                app.state.outbox_worker.request_stop()
            for task in (recovery_task, poller_task, reminder_task, outbox_task):
                if task is not None:
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass
            if poller_client is not None:
                await poller_client.close()
            if outbox_client is not None:
                await outbox_client.close()

    app = FastAPI(
        title="Dellivery NDR Rescue Agent",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.settings = settings

    cors_list = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    if custom_settings is not None:
        _, session_factory = create_engine_and_sessionmaker(custom_settings.database_url)

        async def _override_db():
            async with session_factory() as session:
                yield session

        from app.db.session import get_db_session

        app.dependency_overrides[get_db_session] = _override_db

    app.include_router(health_routes.router)
    app.include_router(ops_routes.router)
    app.include_router(chat_routes.router)
    if settings.tms_webhook_enabled:
        app.include_router(webhook_routes.router)
    if settings.eval_endpoints_enabled:
        app.include_router(eval_routes.router)
        logger.info("Evaluation endpoints enabled at /api/eval/*")

    return app


app = create_app()
