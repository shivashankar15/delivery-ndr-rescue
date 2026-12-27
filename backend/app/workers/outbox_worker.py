import asyncio
from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import get_logger
from app.integrations.tms_client import TmsGatewayPort
from app.services.outbox_service import OutboxService

logger = get_logger(__name__)


class OutboxRetryWorker:
    """
    Periodic background worker that retries/reconciles due PENDING outbox entries
    (whose ``next_retry_at`` backoff window has elapsed) and stale IN_FLIGHT entries.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        tms_client: TmsGatewayPort,
        *,
        poll_interval_seconds: int = 10,
        min_inflight_age_seconds: int = 60,
        readiness_check: Callable[[], Awaitable[bool]] | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.tms_client = tms_client
        self.poll_interval_seconds = poll_interval_seconds
        self.min_inflight_age_seconds = min_inflight_age_seconds
        self.readiness_check = readiness_check
        self._stop_event = asyncio.Event()

    async def process_due_outbox(self) -> int:
        if self.readiness_check is not None:
            ready = await self.readiness_check()
            if not ready:
                return 0

        async with self.session_factory() as session:
            processed = await OutboxService(session, self.tms_client).reconcile_pending_outbox(
                respect_backoff=True,
                min_inflight_age_seconds=self.min_inflight_age_seconds,
            )
            if processed:
                logger.info(
                    "OutboxRetryWorker processed due outbox entries",
                    extra={"extra_fields": {"processed": processed}},
                )
            return processed

    def request_stop(self) -> None:
        self._stop_event.set()

    async def run_forever(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.process_due_outbox()
            except Exception as exc:
                logger.warning(
                    "OutboxRetryWorker sweep failed",
                    extra={"extra_fields": {"error_type": type(exc).__name__}},
                )
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=float(self.poll_interval_seconds)
                )
            except asyncio.TimeoutError:
                continue
