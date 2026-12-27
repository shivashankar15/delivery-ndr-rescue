import os
from datetime import timedelta, timezone

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.time import utc_now
from app.models import OutboxStatus, Shipment, TmsWriteOutbox

RUN_PG = os.getenv("RUN_POSTGRES_TESTS") == "1"
PG_URL = os.getenv(
    "POSTGRES_TEST_URL",
    "postgresql+asyncpg://dellivery:dellivery@localhost:5433/dellivery_ndr_test",
)


pytestmark = pytest.mark.skipif(
    not RUN_PG,
    reason="Set RUN_POSTGRES_TESTS=1 with running PostgreSQL 16 to execute live PG verification.",
)


async def test_postgres_schema_constraints_timezone_and_skip_locked() -> None:
    engine = create_async_engine(PG_URL)
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)

    try:
        # 1. Verify expected migrated tables exist in PostgreSQL
        async with factory() as s:
            tables_res = await s.execute(
                text(
                    "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
                )
            )
            table_names = {row[0] for row in tables_res.fetchall()}
            for expected in {
                "shipments",
                "ndr_events",
                "opt_outs",
                "conversations",
                "messages",
                "tms_write_outbox",
                "audit_logs",
                "brand_configs",
                "alembic_version",
            }:
                assert expected in table_names

        # 2. Verify TIMESTAMPTZ preservation & unique constraints + FOR UPDATE SKIP LOCKED
        awb = "PGVERIFY001"
        op_id = "pg-op-verify-1"
        idem_key = "11111111-1111-5111-8111-111111111111"
        retry_at = utc_now() - timedelta(seconds=10)

        async with factory() as s:
            await s.execute(text("DELETE FROM tms_write_outbox WHERE awb = :awb"), {"awb": awb})
            await s.execute(text("DELETE FROM shipments WHERE awb = :awb"), {"awb": awb})
            s.add(
                Shipment(
                    awb=awb,
                    brand="Wakefit",
                    payment_mode="COD",
                    cod_amount=500,
                    tms_status="NDR",
                    address_line1="10 MG Rd",
                    address_city="Bengaluru",
                    address_pincode="560038",
                )
            )
            await s.flush()
            s.add(
                TmsWriteOutbox(
                    awb=awb,
                    ndr_id="PG_NDR_1",
                    action_type="reattempt",
                    operation_identity=op_id,
                    idempotency_key=idem_key,
                    payload_json={"date": "2026-12-28", "slot": "morning"},
                    status=OutboxStatus.PENDING.value,
                    next_retry_at=retry_at,
                )
            )
            await s.commit()

        # Verify unique constraint on operation_identity rejects duplicate insert
        async with factory() as s:
            s.add(
                TmsWriteOutbox(
                    awb=awb,
                    ndr_id="PG_NDR_1",
                    action_type="reattempt",
                    operation_identity=op_id,
                    idempotency_key="22222222-2222-5222-8222-222222222222",
                    payload_json={"date": "2026-12-28", "slot": "morning"},
                    status=OutboxStatus.PENDING.value,
                )
            )
            with pytest.raises(IntegrityError):
                await s.commit()
            await s.rollback()

        # Verify two concurrent Postgres workers using SELECT ... FOR UPDATE SKIP LOCKED
        async with factory() as w1, factory() as w2:
            row1 = (
                await w1.execute(
                    select(TmsWriteOutbox)
                    .where(TmsWriteOutbox.awb == awb)
                    .with_for_update(skip_locked=True)
                )
            ).scalar_one_or_none()
            assert row1 is not None
            assert row1.next_retry_at is not None
            assert row1.next_retry_at.tzinfo == timezone.utc

            # Worker 2 must skip the locked row cleanly without blocking or double-claiming
            row2 = (
                await w2.execute(
                    select(TmsWriteOutbox)
                    .where(TmsWriteOutbox.awb == awb)
                    .with_for_update(skip_locked=True)
                )
            ).scalar_one_or_none()
            assert row2 is None
            await w1.rollback()
            await w2.rollback()
    finally:
        await engine.dispose()
