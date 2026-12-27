from collections import Counter, defaultdict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.logging import scrub_pii_value
from app.models import (
    AuditLog,
    Conversation,
    ConversationState,
    Message,
    NdrEvent,
    OutboxStatus,
    Shipment,
    TmsWriteOutbox,
)
from app.schemas.ops import (
    ActivityItem,
    DailyTrendPoint,
    DistributionItem,
    OpsMetricsResponse,
)

_IN_PROGRESS_STATES = frozenset(
    {
        ConversationState.INITIATED.value,
        ConversationState.AWAITING_CUSTOMER.value,
        ConversationState.COLLECTING_SLOT.value,
        ConversationState.COLLECTING_ADDRESS.value,
        ConversationState.COLLECTING_LANDMARK.value,
        ConversationState.COLLECTING_PAYMENT_CONFIRMATION.value,
        ConversationState.AWAITING_FINAL_CONFIRMATION.value,
        ConversationState.ACTION_PENDING.value,
    }
)
_RESCUE_ACTIONS = frozenset({"reattempt", "address", "payment-mode"})
_RESOLVED_ACTIONS = frozenset({"reattempt", "address", "payment-mode", "rto"})


class MetricsService:
    """
    Computes operational KPIs directly from persisted PostgreSQL/SQLite tables
    using non-overlapping, unique-shipment metric definitions.
    """

    def __init__(
        self, session: AsyncSession, settings: Settings | None = None
    ) -> None:
        self.session = session
        self.settings = settings or get_settings()

    async def compute_metrics(self) -> OpsMetricsResponse:
        shipments = (await self.session.execute(select(Shipment))).scalars().all()
        ndr_events = (await self.session.execute(select(NdrEvent))).scalars().all()
        conversations = (await self.session.execute(select(Conversation))).scalars().all()
        outbox_rows = (await self.session.execute(select(TmsWriteOutbox))).scalars().all()
        outbound_awbs_rows = (
            await self.session.execute(
                select(Conversation.awb)
                .join(Message, Message.conversation_id == Conversation.id)
                .where(Message.sender.in_(["AI", "HUMAN"]))
                .distinct()
            )
        ).scalars().all()
        recent_audits = (
            await self.session.execute(
                select(AuditLog).order_by(AuditLog.created_at.desc()).limit(15)
            )
        ).scalars().all()

        total_ndr_shipments = len({s.awb for s in shipments})
        contacted_awbs = set(outbound_awbs_rows)
        customers_contacted = len(contacted_awbs)

        # Latest conversation per AWB
        latest_conv_by_awb: dict[str, Conversation] = {}
        for conv in sorted(conversations, key=lambda c: c.created_at):
            latest_conv_by_awb[conv.awb] = conv

        in_progress_awbs = {
            awb
            for awb, conv in latest_conv_by_awb.items()
            if conv.state in _IN_PROGRESS_STATES and not conv.human_takeover
        }

        # Verified TMS outcomes (never count PENDING, IN_FLIGHT, FAILED_VALIDATION, or NEEDS_HUMAN_REVIEW)
        rescued_awbs: set[str] = set()
        rto_awbs: set[str] = set()
        resolved_awbs: set[str] = set()
        ambiguous_awbs: set[str] = set()

        for ob in outbox_rows:
            if ob.status == OutboxStatus.SUCCEEDED.value:
                if ob.action_type in _RESCUE_ACTIONS:
                    rescued_awbs.add(ob.awb)
                if ob.action_type == "rto":
                    rto_awbs.add(ob.awb)
                if ob.action_type in _RESOLVED_ACTIONS:
                    resolved_awbs.add(ob.awb)
            elif ob.status == OutboxStatus.NEEDS_HUMAN_REVIEW.value:
                ambiguous_awbs.add(ob.awb)

        for shp in shipments:
            if shp.tms_status == "RTO_CONFIRMED":
                rto_awbs.add(shp.awb)
                resolved_awbs.add(shp.awb)

        for awb, conv in latest_conv_by_awb.items():
            if conv.state == ConversationState.RESOLVED.value and conv.resolution_action in {
                "reattempt",
                "address_update",
                "prepaid",
                "rto",
            }:
                # Count resolved only if verified outbox or non-pending state
                if awb in resolved_awbs or not any(
                    o.awb == awb and o.status != OutboxStatus.SUCCEEDED.value for o in outbox_rows
                ):
                    resolved_awbs.add(awb)

        pending_human_awbs = {
            awb
            for awb, conv in latest_conv_by_awb.items()
            if conv.human_takeover or conv.state == ConversationState.HUMAN_HANDOFF.value
        } | ambiguous_awbs

        rescued_count = len(rescued_awbs)
        rescued_pct = (
            round((rescued_count / customers_contacted) * 100.0, 2)
            if customers_contacted > 0
            else 0.0
        )

        # Time to resolve = resolved_at - first_outreach_at
        resolution_minutes: list[float] = []
        for conv in conversations:
            if (
                conv.state == ConversationState.RESOLVED.value
                and conv.resolved_at is not None
                and conv.first_outreach_at is not None
            ):
                delta = (conv.resolved_at - conv.first_outreach_at).total_seconds() / 60.0
                if delta >= 0:
                    resolution_minutes.append(delta)

        avg_res_minutes = (
            round(sum(resolution_minutes) / len(resolution_minutes), 2)
            if resolution_minutes
            else None
        )

        rto_cost = self.settings.estimated_rto_cost_inr
        est_rto_avoided = round(rescued_count * rto_cost, 2)

        ai_cost_total = round(
            sum(float(c.estimated_cost_inr or 0) for c in conversations), 4
        )
        ai_cost_per_rescue = (
            round(ai_cost_total / rescued_count, 4) if rescued_count > 0 else 0.0
        )

        # Reason distribution across latest NDR per AWB
        latest_ndr_by_awb: dict[str, NdrEvent] = {}
        for ndr in sorted(ndr_events, key=lambda e: e.attempted_at):
            latest_ndr_by_awb[ndr.awb] = ndr

        reason_counts = Counter(n.reason_code for n in latest_ndr_by_awb.values())
        lang_counts = Counter(c.detected_language for c in latest_conv_by_awb.values())

        outcome_counts: Counter[str] = Counter()
        for conv in latest_conv_by_awb.values():
            if conv.state == ConversationState.OPTED_OUT.value:
                outcome_counts["opt_out"] += 1
            elif conv.resolution_action:
                outcome_counts[conv.resolution_action] += 1
            elif conv.human_takeover or conv.state == ConversationState.HUMAN_HANDOFF.value:
                outcome_counts["human_handoff"] += 1
            else:
                outcome_counts["in_progress"] += 1

        # Daily rescue trend grouped by NDR attempt date (UTC ISO date)
        daily_map: dict[str, dict[str, int]] = defaultdict(
            lambda: {"total_ndr": 0, "rescued": 0, "rto_confirmed": 0}
        )
        for awb, ndr in latest_ndr_by_awb.items():
            day = ndr.attempted_at.date().isoformat()
            daily_map[day]["total_ndr"] += 1
            if awb in rescued_awbs:
                daily_map[day]["rescued"] += 1
            if awb in rto_awbs:
                daily_map[day]["rto_confirmed"] += 1

        daily_trend = [
            DailyTrendPoint(
                date=day,
                total_ndr=vals["total_ndr"],
                rescued=vals["rescued"],
                rto_confirmed=vals["rto_confirmed"],
            )
            for day, vals in sorted(daily_map.items())[-14:]
        ]

        activity = [
            ActivityItem(
                id=str(a.id),
                entity_type=a.entity_type,
                entity_id=a.entity_id,
                event_type=a.event_type,
                actor=a.actor,
                created_at=a.created_at,
                metadata=scrub_pii_value(a.metadata_json or {}),
            )
            for a in recent_audits
        ]

        return OpsMetricsResponse(
            total_ndr_shipments=total_ndr_shipments,
            customers_contacted=customers_contacted,
            conversations_in_progress=len(in_progress_awbs),
            successfully_resolved=len(resolved_awbs),
            rescued_shipments=rescued_count,
            rescued_percentage=rescued_pct,
            rto_confirmed=len(rto_awbs),
            pending_human_intervention=len(pending_human_awbs),
            average_resolution_time_minutes=avg_res_minutes,
            estimated_rto_cost_per_shipment_inr=rto_cost,
            estimated_rto_cost_avoided_inr=est_rto_avoided,
            estimated_rto_savings_is_estimate=True,
            ai_cost_total_inr=ai_cost_total,
            ai_cost_per_rescued_shipment_inr=ai_cost_per_rescue,
            ndr_reason_distribution=[
                DistributionItem(label=k, count=v) for k, v in reason_counts.most_common()
            ],
            resolution_outcome_distribution=[
                DistributionItem(label=k, count=v) for k, v in outcome_counts.most_common()
            ],
            daily_rescue_trend=daily_trend,
            language_distribution=[
                DistributionItem(label=k, count=v) for k, v in lang_counts.most_common()
            ],
            recent_activity=activity,
        )
