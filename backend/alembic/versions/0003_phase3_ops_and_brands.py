"""Phase 3 ops fields, masked phone identifier, and brand_configs table.

Revision ID: 0003_phase3_ops_and_brands
Revises: 0002_phase2_conversation_states
Create Date: 2026-12-27
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003_phase3_ops_and_brands"
down_revision: Union[str, None] = "0002_phase2_conversation_states"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("shipments") as batch_op:
        batch_op.add_column(sa.Column("customer_phone_masked", sa.String(length=32), nullable=True))

    with op.batch_alter_table("conversations") as batch_op:
        batch_op.add_column(sa.Column("takeover_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("released_at", sa.DateTime(timezone=True), nullable=True))

    op.create_table(
        "brand_configs",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("brand_name", sa.String(length=128), nullable=False, unique=True),
        sa.Column("tone", sa.String(length=32), nullable=False),
        sa.Column("supported_languages", sa.JSON(), nullable=False),
        sa.Column("allowed_actions", sa.JSON(), nullable=False),
        sa.Column("reminder_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("reminder_after_seconds", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_brand_configs_brand_name", "brand_configs", ["brand_name"])


def downgrade() -> None:
    op.drop_table("brand_configs")
    with op.batch_alter_table("conversations") as batch_op:
        batch_op.drop_column("released_at")
        batch_op.drop_column("takeover_at")
    with op.batch_alter_table("shipments") as batch_op:
        batch_op.drop_column("customer_phone_masked")
