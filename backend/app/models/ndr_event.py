from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.time import utc_now
from app.db.base import Base


class NdrEvent(Base):
    __tablename__ = "ndr_events"
    __table_args__ = (
        Index("ix_ndr_events_awb_status", "awb", "tms_ndr_status"),
    )

    ndr_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    awb: Mapped[str] = mapped_column(
        String(64), ForeignKey("shipments.awb", ondelete="CASCADE"), nullable=False, index=True
    )
    reason_code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    courier_remark: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    tms_ndr_status: Mapped[str] = mapped_column(String(32), nullable=False, default="open", index=True)
    preferred_language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    shipment = relationship("Shipment", back_populates="ndr_events")
    conversation = relationship("Conversation", back_populates="ndr_event", uselist=False)
