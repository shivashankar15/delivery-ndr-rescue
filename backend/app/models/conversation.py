import enum
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.time import utc_now
from app.db.base import Base


class ConversationState(str, enum.Enum):
    INITIATED = "INITIATED"
    AWAITING_CUSTOMER = "AWAITING_CUSTOMER"
    COLLECTING_SLOT = "COLLECTING_SLOT"
    COLLECTING_ADDRESS = "COLLECTING_ADDRESS"
    COLLECTING_LANDMARK = "COLLECTING_LANDMARK"
    COLLECTING_PAYMENT_CONFIRMATION = "COLLECTING_PAYMENT_CONFIRMATION"
    AWAITING_FINAL_CONFIRMATION = "AWAITING_FINAL_CONFIRMATION"
    ACTION_PENDING = "ACTION_PENDING"
    RESOLVED = "RESOLVED"
    HUMAN_HANDOFF = "HUMAN_HANDOFF"
    CLOSED = "CLOSED"
    OPTED_OUT = "OPTED_OUT"

    # Phase 1 compatibility aliases
    NEW = "INITIATED"
    OUTREACH_SENT = "AWAITING_CUSTOMER"
    ACTIVE_DIALOGUE = "AWAITING_CUSTOMER"
    AWAITING_CONFIRMATION = "AWAITING_FINAL_CONFIRMATION"
    WRITING_TMS = "ACTION_PENDING"
    REMINDER_SENT = "AWAITING_CUSTOMER"
    ESCALATED_TO_OPS = "HUMAN_HANDOFF"
    HUMAN_TAKEOVER = "HUMAN_HANDOFF"
    NEEDS_HUMAN_REVIEW = "HUMAN_HANDOFF"


TERMINAL_OR_PAUSED_STATES = frozenset(
    {
        ConversationState.RESOLVED.value,
        ConversationState.HUMAN_HANDOFF.value,
        ConversationState.CLOSED.value,
        ConversationState.OPTED_OUT.value,
    }
)


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        CheckConstraint(
            "state IN ('INITIATED','AWAITING_CUSTOMER','COLLECTING_SLOT',"
            "'COLLECTING_ADDRESS','COLLECTING_LANDMARK','COLLECTING_PAYMENT_CONFIRMATION',"
            "'AWAITING_FINAL_CONFIRMATION','ACTION_PENDING','RESOLVED',"
            "'HUMAN_HANDOFF','CLOSED','OPTED_OUT')",
            name="ck_conversations_valid_state",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    ndr_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("ndr_events.ndr_id", ondelete="CASCADE"), nullable=False, unique=True, index=True
    )
    awb: Mapped[str] = mapped_column(
        String(64), ForeignKey("shipments.awb", ondelete="CASCADE"), nullable=False, index=True
    )
    state: Mapped[str] = mapped_column(
        String(32), nullable=False, default=ConversationState.INITIATED.value, index=True
    )
    detected_language: Mapped[str] = mapped_column(String(16), nullable=False, default="en")

    human_takeover: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    assigned_operator: Mapped[str | None] = mapped_column(String(128), nullable=True)
    takeover_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    reminder_sent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    reminder_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    draft_action_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    resolution_action: Mapped[str | None] = mapped_column(String(64), nullable=True)

    turn_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    llm_tokens_in: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    llm_tokens_out: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    estimated_cost_inr: Mapped[Decimal] = mapped_column(
        Numeric(10, 4), nullable=False, default=Decimal("0.0000")
    )

    first_outreach_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_agent_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_customer_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    ndr_event = relationship("NdrEvent", back_populates="conversation")
    shipment = relationship("Shipment", back_populates="conversations")
    messages = relationship(
        "Message", back_populates="conversation", cascade="all, delete-orphan", order_by="Message.turn_index"
    )
