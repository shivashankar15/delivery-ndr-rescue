"""Initial schema for 7 core NDR rescue entities.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-27
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0001_initial_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "shipments",
        sa.Column("awb", sa.String(length=64), primary_key=True),
        sa.Column("brand", sa.String(length=128), nullable=False),
        sa.Column("payment_mode", sa.String(length=32), nullable=False),
        sa.Column("cod_amount", sa.Integer(), nullable=False),
        sa.Column("tms_status", sa.String(length=64), nullable=False),
        sa.Column("opted_out", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("customer_name", sa.String(length=128), nullable=True),
        sa.Column("customer_phone_hash", sa.String(length=64), nullable=True),
        sa.Column("address_line1", sa.String(length=256), nullable=False),
        sa.Column("address_landmark", sa.String(length=256), nullable=True),
        sa.Column("address_city", sa.String(length=128), nullable=False),
        sa.Column("address_pincode", sa.String(length=16), nullable=False),
        sa.Column("next_attempt_date", sa.Date(), nullable=True),
        sa.Column("next_attempt_slot", sa.String(length=32), nullable=True),
        sa.Column("payment_link", sa.String(length=512), nullable=True),
        sa.Column("items_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_shipments_brand", "shipments", ["brand"])
    op.create_index("ix_shipments_tms_status", "shipments", ["tms_status"])
    op.create_index("ix_shipments_opted_out", "shipments", ["opted_out"])
    op.create_index("ix_shipments_customer_phone_hash", "shipments", ["customer_phone_hash"])

    op.create_table(
        "ndr_events",
        sa.Column("ndr_id", sa.String(length=64), primary_key=True),
        sa.Column("awb", sa.String(length=64), sa.ForeignKey("shipments.awb", ondelete="CASCADE"), nullable=False),
        sa.Column("reason_code", sa.String(length=64), nullable=False),
        sa.Column("courier_remark", sa.String(length=256), nullable=False),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("tms_ndr_status", sa.String(length=32), nullable=False),
        sa.Column("preferred_language", sa.String(length=16), nullable=True),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_ndr_events_awb", "ndr_events", ["awb"])
    op.create_index("ix_ndr_events_reason_code", "ndr_events", ["reason_code"])
    op.create_index("ix_ndr_events_attempted_at", "ndr_events", ["attempted_at"])
    op.create_index("ix_ndr_events_tms_ndr_status", "ndr_events", ["tms_ndr_status"])
    op.create_index("ix_ndr_events_awb_status", "ndr_events", ["awb", "tms_ndr_status"])

    op.create_table(
        "opt_outs",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("awb", sa.String(length=64), nullable=False, unique=True),
        sa.Column("phone_hash", sa.String(length=64), nullable=True),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("tms_synced", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("opted_out_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_opt_outs_awb", "opt_outs", ["awb"])
    op.create_index("ix_opt_outs_phone_hash", "opt_outs", ["phone_hash"])

    op.create_table(
        "conversations",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("ndr_id", sa.String(length=64), sa.ForeignKey("ndr_events.ndr_id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("awb", sa.String(length=64), sa.ForeignKey("shipments.awb", ondelete="CASCADE"), nullable=False),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column("detected_language", sa.String(length=16), nullable=False),
        sa.Column("human_takeover", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("assigned_operator", sa.String(length=128), nullable=True),
        sa.Column("reminder_sent", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("reminder_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("draft_action_json", sa.JSON(), nullable=True),
        sa.Column("resolution_action", sa.String(length=64), nullable=True),
        sa.Column("turn_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("llm_tokens_in", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("llm_tokens_out", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("estimated_cost_inr", sa.Numeric(10, 4), nullable=False, server_default="0.0000"),
        sa.Column("first_outreach_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "state IN ('NEW','OUTREACH_SENT','ACTIVE_DIALOGUE','AWAITING_CONFIRMATION',"
            "'WRITING_TMS','REMINDER_SENT','ESCALATED_TO_OPS','HUMAN_TAKEOVER',"
            "'OPTED_OUT','RESOLVED','NEEDS_HUMAN_REVIEW')",
            name="ck_conversations_valid_state",
        ),
    )
    op.create_index("ix_conversations_ndr_id", "conversations", ["ndr_id"])
    op.create_index("ix_conversations_awb", "conversations", ["awb"])
    op.create_index("ix_conversations_state", "conversations", ["state"])
    op.create_index("ix_conversations_human_takeover", "conversations", ["human_takeover"])

    op.create_table(
        "messages",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("conversation_id", sa.Uuid(as_uuid=True), sa.ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("sender", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("language", sa.String(length=16), nullable=True),
        sa.Column("turn_index", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_messages_conversation_id", "messages", ["conversation_id"])
    op.create_index("ix_messages_conv_turn", "messages", ["conversation_id", "turn_index"])

    op.create_table(
        "tms_write_outbox",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("conversation_id", sa.Uuid(as_uuid=True), sa.ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True),
        sa.Column("awb", sa.String(length=64), sa.ForeignKey("shipments.awb", ondelete="CASCADE"), nullable=False),
        sa.Column("ndr_id", sa.String(length=64), nullable=True),
        sa.Column("action_type", sa.String(length=32), nullable=False),
        sa.Column("operation_identity", sa.String(length=192), nullable=False),
        sa.Column("idempotency_key", sa.String(length=64), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_http_status", sa.Integer(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("response_json", sa.JSON(), nullable=True),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("operation_identity", name="uq_outbox_operation_identity"),
        sa.UniqueConstraint("idempotency_key", name="uq_outbox_idempotency_key"),
    )
    op.create_index("ix_tms_write_outbox_conversation_id", "tms_write_outbox", ["conversation_id"])
    op.create_index("ix_tms_write_outbox_awb", "tms_write_outbox", ["awb"])
    op.create_index("ix_tms_write_outbox_ndr_id", "tms_write_outbox", ["ndr_id"])
    op.create_index("ix_tms_write_outbox_action_type", "tms_write_outbox", ["action_type"])
    op.create_index("ix_tms_write_outbox_status", "tms_write_outbox", ["status"])

    op.create_table(
        "audit_logs",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("entity_type", sa.String(length=64), nullable=False),
        sa.Column("entity_id", sa.String(length=64), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("actor", sa.String(length=64), nullable=False),
        sa.Column("metadata_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_audit_logs_entity", "audit_logs", ["entity_type", "entity_id"])
    op.create_index("ix_audit_logs_event_type", "audit_logs", ["event_type"])
    op.create_index("ix_audit_logs_created_at", "audit_logs", ["created_at"])


def downgrade() -> None:
    op.drop_table("audit_logs")
    op.drop_table("tms_write_outbox")
    op.drop_table("messages")
    op.drop_table("conversations")
    op.drop_table("opt_outs")
    op.drop_table("ndr_events")
    op.drop_table("shipments")
