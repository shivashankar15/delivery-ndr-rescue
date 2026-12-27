from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import utc_now
from app.models import AuditLog, BrandConfig, Shipment
from app.schemas.ops import BrandConfigResponse, BrandConfigUpdateRequest

MANDATORY_SAFETY_POLICIES = [
    "STOP / opt-out immediately suppresses all automated and operator outreach",
    "Never promise discounts, refunds, or free delivery",
    "Never double-book a delivery re-attempt",
    "Never send customer phone numbers or full addresses to external LLMs or logs",
    "Human takeover immediately pauses AI auto-replies",
]


class BrandService:
    """Manages per-brand communication & action configuration without weakening safety rules."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    @staticmethod
    def _to_response(cfg: BrandConfig) -> BrandConfigResponse:
        return BrandConfigResponse(
            brand_name=cfg.brand_name,
            tone=cfg.tone,
            supported_languages=list(cfg.supported_languages),
            allowed_actions=list(cfg.allowed_actions),
            reminder_enabled=cfg.reminder_enabled,
            reminder_after_seconds=cfg.reminder_after_seconds,
            mandatory_safety_policies=MANDATORY_SAFETY_POLICIES,
        )

    async def list_brands(self) -> list[BrandConfigResponse]:
        configs = (
            await self.session.execute(select(BrandConfig).order_by(BrandConfig.brand_name))
        ).scalars().all()
        by_name = {c.brand_name: c for c in configs}

        # Include any brands observed in shipments that don't yet have an explicit override
        shipment_brands = (
            await self.session.execute(select(Shipment.brand).distinct().order_by(Shipment.brand))
        ).scalars().all()

        results: list[BrandConfigResponse] = []
        seen: set[str] = set()
        for name in sorted(set(by_name.keys()) | set(shipment_brands)):
            if name in seen:
                continue
            seen.add(name)
            if name in by_name:
                results.append(self._to_response(by_name[name]))
            else:
                results.append(
                    BrandConfigResponse(
                        brand_name=name,
                        tone="empathetic_concise",
                        supported_languages=["en", "hi", "hinglish", "ta", "kn"],
                        allowed_actions=["reattempt", "address_update", "payment-mode", "rto"],
                        reminder_enabled=True,
                        reminder_after_seconds=None,
                        mandatory_safety_policies=MANDATORY_SAFETY_POLICIES,
                    )
                )
        return results

    async def upsert_brand(
        self, brand_name: str, payload: BrandConfigUpdateRequest, *, actor: str = "OPS"
    ) -> BrandConfigResponse:
        cfg = (
            await self.session.execute(
                select(BrandConfig).where(BrandConfig.brand_name == brand_name)
            )
        ).scalar_one_or_none()

        if cfg is None:
            cfg = BrandConfig(
                brand_name=brand_name,
                tone=payload.tone,
                supported_languages=list(payload.supported_languages),
                allowed_actions=list(payload.allowed_actions),
                reminder_enabled=payload.reminder_enabled,
                reminder_after_seconds=payload.reminder_after_seconds,
            )
            self.session.add(cfg)
        else:
            cfg.tone = payload.tone
            cfg.supported_languages = list(payload.supported_languages)
            cfg.allowed_actions = list(payload.allowed_actions)
            cfg.reminder_enabled = payload.reminder_enabled
            cfg.reminder_after_seconds = payload.reminder_after_seconds
            cfg.updated_at = utc_now()

        self.session.add(
            AuditLog(
                entity_type="brand_config",
                entity_id=brand_name,
                event_type="BRAND_CONFIG_UPDATED",
                actor=actor,
                metadata_json={
                    "tone": cfg.tone,
                    "supported_languages": cfg.supported_languages,
                    "allowed_actions": cfg.allowed_actions,
                    "reminder_enabled": cfg.reminder_enabled,
                },
            )
        )
        await self.session.commit()
        return self._to_response(cfg)
