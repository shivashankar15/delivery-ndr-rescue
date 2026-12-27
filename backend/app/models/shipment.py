from datetime import date, datetime
from typing import Any

from sqlalchemy import JSON, Boolean, Date, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.time import utc_now
from app.db.base import Base


class Shipment(Base):
    __tablename__ = "shipments"

    awb: Mapped[str] = mapped_column(String(64), primary_key=True)
    brand: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    payment_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="COD")
    cod_amount: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tms_status: Mapped[str] = mapped_column(String(64), nullable=False, default="NDR", index=True)
    opted_out: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)

    customer_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    customer_phone_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    customer_phone_masked: Mapped[str | None] = mapped_column(String(32), nullable=True)

    address_line1: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    address_landmark: Mapped[str | None] = mapped_column(String(256), nullable=True)
    address_city: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    address_pincode: Mapped[str] = mapped_column(String(16), nullable=False, default="")

    next_attempt_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    next_attempt_slot: Mapped[str | None] = mapped_column(String(32), nullable=True)
    payment_link: Mapped[str | None] = mapped_column(String(512), nullable=True)
    items_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    ndr_events = relationship("NdrEvent", back_populates="shipment", cascade="all, delete-orphan")
    conversations = relationship("Conversation", back_populates="shipment")
