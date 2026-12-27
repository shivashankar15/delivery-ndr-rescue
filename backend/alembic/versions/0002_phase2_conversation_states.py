"""Phase 2 conversation states and message timestamp tracking.

Revision ID: 0002_phase2_conversation_states
Revises: 0001_initial_schema
Create Date: 2026-12-27
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002_phase2_conversation_states"
down_revision: Union[str, None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Map any legacy Phase 1 state strings before tightening the CheckConstraint
    op.execute("UPDATE conversations SET state = 'INITIATED' WHERE state = 'NEW'")
    op.execute(
        "UPDATE conversations SET state = 'AWAITING_CUSTOMER' "
        "WHERE state IN ('OUTREACH_SENT', 'ACTIVE_DIALOGUE', 'REMINDER_SENT')"
    )
    op.execute(
        "UPDATE conversations SET state = 'AWAITING_FINAL_CONFIRMATION' "
        "WHERE state = 'AWAITING_CONFIRMATION'"
    )
    op.execute("UPDATE conversations SET state = 'ACTION_PENDING' WHERE state = 'WRITING_TMS'")
    op.execute(
        "UPDATE conversations SET state = 'HUMAN_HANDOFF' "
        "WHERE state IN ('ESCALATED_TO_OPS', 'HUMAN_TAKEOVER', 'NEEDS_HUMAN_REVIEW')"
    )

    with op.batch_alter_table("conversations") as batch_op:
        batch_op.drop_constraint("ck_conversations_valid_state", type_="check")
        batch_op.create_check_constraint(
            "ck_conversations_valid_state",
            "state IN ('INITIATED','AWAITING_CUSTOMER','COLLECTING_SLOT',"
            "'COLLECTING_ADDRESS','COLLECTING_LANDMARK','COLLECTING_PAYMENT_CONFIRMATION',"
            "'AWAITING_FINAL_CONFIRMATION','ACTION_PENDING','RESOLVED',"
            "'HUMAN_HANDOFF','CLOSED','OPTED_OUT')",
        )
        batch_op.add_column(
            sa.Column("last_agent_message_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(
            sa.Column("last_customer_message_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.create_index("ix_conversations_reminder_sent", ["reminder_sent"])


def downgrade() -> None:
    with op.batch_alter_table("conversations") as batch_op:
        batch_op.drop_index("ix_conversations_reminder_sent")
        batch_op.drop_column("last_customer_message_at")
        batch_op.drop_column("last_agent_message_at")
        batch_op.drop_constraint("ck_conversations_valid_state", type_="check")
        batch_op.create_check_constraint(
            "ck_conversations_valid_state",
            "state IN ('NEW','OUTREACH_SENT','ACTIVE_DIALOGUE','AWAITING_CONFIRMATION',"
            "'WRITING_TMS','REMINDER_SENT','ESCALATED_TO_OPS','HUMAN_TAKEOVER',"
            "'OPTED_OUT','RESOLVED','NEEDS_HUMAN_REVIEW')",
        )
