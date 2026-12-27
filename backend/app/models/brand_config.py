import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Integer, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.core.time import utc_now
from app.db.base import Base


class BrandConfig(Base):
    __tablename__ = "brand_configs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    brand_name: Mapped[str] = mapped_column(String(128), nullable=False, unique=True, index=True)
    tone: Mapped[str] = mapped_column(String(32), nullable=False, default="empathetic_concise")
    supported_languages: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=lambda: ["en", "hi", "hinglish", "ta", "kn"]
    )
    allowed_actions: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=lambda: ["reattempt", "address_update", "payment-mode", "rto"]
    )
    reminder_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    reminder_after_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )
