import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.orchestrator import ConversationOrchestrator
from app.core.logging import get_logger
from app.integrations.tms_client import RequestPriority, TmsError, TmsGatewayPort
from app.services.ndr_ingestion import NdrIngestionService

logger = get_logger(__name__)


@dataclass
class PollStats:
    pages_fetched: int = 0
    events_seen: int = 0
    new_events: int = 0
    skipped_existing_or_opted_out: int = 0
    last_page_completed: int = 0


class NdrPoller:
    """
    Paginated background poller for GET /v1/ndr?status=open.
    Uses LOW request priority so live customer actions & write-backs take precedence,
    and retains page cursor progress across transient polling failures.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        tms_client: TmsGatewayPort,
        *,
        per_page: int = 50,
        poll_interval_seconds: int = 20,
        readiness_check: Callable[[], Awaitable[bool]] | None = None,
        on_gateway_ready: Callable[[], Awaitable[None]] | None = None,
        auto_outreach_enabled: bool = False,
    ) -> None:
        self.session_factory = session_factory
        self.tms_client = tms_client
        self.per_page = per_page
        self.poll_interval_seconds = poll_interval_seconds
        self._readiness_check = readiness_check
        self._on_gateway_ready = on_gateway_ready
        self.auto_outreach_enabled = auto_outreach_enabled
        self._next_page: int = 1
        self._stop_event = asyncio.Event()
        self._high_priority_inflight = 0

    def mark_high_priority_active(self, active: bool) -> None:
        if active:
            self._high_priority_inflight += 1
        else:
            self._high_priority_inflight = max(0, self._high_priority_inflight - 1)

    async def poll_once(self, *, max_pages: int | None = None) -> PollStats:
        stats = PollStats()
        if self._readiness_check is not None:
            is_ready = await self._readiness_check()
            if not is_ready:
                logger.info(
                    "Deferring NDR poll cycle until Rust TMS gateway /readyz is 200 OK"
                )
                return stats
        if self._on_gateway_ready is not None:
            callback = self._on_gateway_ready
            self._on_gateway_ready = None
            await callback()

        page = self._next_page

        while True:
            if max_pages is not None and stats.pages_fetched >= max_pages:
                self._next_page = page
                break

            # Yield briefly while live high-priority customer actions/writes are in flight
            while self._high_priority_inflight > 0 and not self._stop_event.is_set():
                await asyncio.sleep(0.1)

            try:
                ndr_page = await self.tms_client.get_ndr_page(
                    status="open",
                    page=page,
                    per_page=self.per_page,
                    priority=RequestPriority.LOW,
                )
            except TmsError as exc:
                # Preserve self._next_page so next cycle resumes from the failed page
                self._next_page = page
                logger.warning(
                    "NDR poll page failed; preserving cursor for next cycle",
                    extra={"extra_fields": {"page": page, "error": str(exc)}},
                )
                break

            stats.pages_fetched += 1
            stats.last_page_completed = page

            async with self.session_factory() as session:
                svc = NdrIngestionService(session)
                events_for_outreach = []
                for ev in ndr_page.data:
                    stats.events_seen += 1
                    res = await svc.ingest_event(ev)
                    if res.is_new_ndr:
                        stats.new_events += 1
                    if not res.should_contact:
                        stats.skipped_existing_or_opted_out += 1
                    elif self.auto_outreach_enabled and res.is_new_ndr:
                        events_for_outreach.append(ev)
                await session.commit()
                if events_for_outreach:
                    orch = ConversationOrchestrator(session, self.tms_client)
                    for ev in events_for_outreach:
                        await orch.initiate_outreach_for_ndr(ev)

            if ndr_page.next_page is None:
                self._next_page = 1
                break

            page = ndr_page.next_page
            self._next_page = page

        return stats

    def request_stop(self) -> None:
        self._stop_event.set()

    async def run_forever(self) -> None:
        logger.info("Starting background NDR poller")
        while not self._stop_event.is_set():
            try:
                stats = await self.poll_once()
                logger.info(
                    "NDR poll cycle complete",
                    extra={
                        "extra_fields": {
                            "pages_fetched": stats.pages_fetched,
                            "events_seen": stats.events_seen,
                            "new_events": stats.new_events,
                            "resume_page": self._next_page,
                        }
                    },
                )
            except Exception as exc:  # pragma: no cover - defensive loop guard
                logger.exception(
                    "Unexpected error in NDR poller loop",
                    extra={"extra_fields": {"error": str(exc)}},
                )

            try:
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=self.poll_interval_seconds
                )
            except asyncio.TimeoutError:
                continue
