import asyncio
import os

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.db.base import Base
from app.db.session import create_engine_and_sessionmaker
from app.integrations.tms_client import TmsClient
from app.main import create_app

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("RUN_SANDBOX_TESTS") != "1",
        reason="Set RUN_SANDBOX_TESTS=1 to run live Dellivery TMS sandbox integration tests",
    ),
]


async def test_live_tms_sandbox_client_and_eval_endpoints(tmp_path) -> None:
    tenant = await TmsClient.create_sandbox_tenant("pytest-phase4-integration")
    assert tenant.api_key
    assert tenant.ndr_events == 2000

    async with TmsClient(tenant.api_key) as client:
        page = await client.get_ndr_page(status="open", page=1, per_page=3)
        assert len(page.data) == 3
        assert page.next_page == 2

        pin_ok = await client.check_pincode("560038")
        assert pin_ok.valid is True and pin_ok.serviceable is True

        pin_bad = await client.check_pincode("41102")
        assert pin_bad.valid is False and pin_bad.serviceable is False

        target_awb = page.data[0].awb
        shp = await client.get_shipment(target_awb)
        assert shp.awb == target_awb

    # Seed isolated sandbox NDRs for live failure/contract verification
    async with TmsClient(tenant.api_key) as client:
        r_cod = await client._client.post(
            "/v1/sandbox/ndr",
            json={"reason_code": "COD_NOT_READY", "language": "en", "customer_name": "Sandbox Prepaid"},
            headers={"Authorization": f"Bearer {tenant.api_key}"},
        )
        r_cod.raise_for_status()
        prepaid_awb = r_cod.json()["awb"]

        r_rea = await client._client.post(
            "/v1/sandbox/ndr",
            json={"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "hinglish", "customer_name": "Sandbox Reattempt"},
            headers={"Authorization": f"Bearer {tenant.api_key}"},
        )
        r_rea.raise_for_status()
        reattempt_awb = r_rea.json()["awb"]

        r_stop = await client._client.post(
            "/v1/sandbox/ndr",
            json={"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en", "customer_name": "Sandbox Stop"},
            headers={"Authorization": f"Bearer {tenant.api_key}"},
        )
        r_stop.raise_for_status()
        stop_awb = r_stop.json()["awb"]

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'sandbox_eval.db'}"
    engine, _ = create_engine_and_sessionmaker(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()

    settings = Settings(
        _env_file=None,
        app_env="test",
        eval_endpoints_enabled=True,
        ndr_poller_enabled=False,
        reminder_worker_enabled=False,
        outbox_worker_enabled=False,
        tms_gateway_mode="python",
        database_url=db_url,
        llm_provider="fallback",
    )
    app = create_app(custom_settings=settings)

    with TestClient(app) as web:
        # 1. COD -> Prepaid flow (verifies payment_link and open-NDR status)
        start = web.post(
            "/api/eval/conversations",
            json={"awb": prepaid_awb, "tms_api_key": tenant.api_key},
        )
        assert start.status_code == 200
        conv_id = start.json()["conversation_id"]
        web.post(
            f"/api/eval/conversations/{conv_id}/messages",
            json={"text": "I did not have cash. Can I pay online instead?"},
        )
        t2 = web.post(
            f"/api/eval/conversations/{conv_id}/messages",
            json={"text": "Yes, correct"},
        )
        assert t2.status_code == 200
        assert "https://" in t2.json()["messages"][0]["text"]

        # 2. Reattempt + duplicate confirmation protection against live TMS timeline
        start_r = web.post(
            "/api/eval/conversations",
            json={"awb": reattempt_awb, "tms_api_key": tenant.api_key},
        )
        cid_r = start_r.json()["conversation_id"]
        web.post(f"/api/eval/conversations/{cid_r}/messages", json={"text": "kal subah bhej do"})
        c_first = web.post(f"/api/eval/conversations/{cid_r}/messages", json={"text": "Haan sahi hai"})
        c_dup = web.post(f"/api/eval/conversations/{cid_r}/messages", json={"text": "Haan sahi hai"})
        assert len(c_first.json()["messages"]) == 1
        assert c_dup.json()["messages"] == []

        # 3. STOP opt-out against live TMS
        start_s = web.post(
            "/api/eval/conversations",
            json={"awb": stop_awb, "tms_api_key": tenant.api_key},
        )
        cid_s = start_s.json()["conversation_id"]
        s1 = web.post(f"/api/eval/conversations/{cid_s}/messages", json={"text": "STOP"})
        s2 = web.post(f"/api/eval/conversations/{cid_s}/messages", json={"text": "hello"})
        assert len(s1.json()["messages"]) == 1
        assert s2.json()["messages"] == []

    async with TmsClient(tenant.api_key) as client:
        updated_prepaid = await client.get_shipment(prepaid_awb)
        assert updated_prepaid.payment_mode == "PREPAID_PENDING"
        assert updated_prepaid.payment_link is not None
        # Verify open-NDR drift in live TMS after payment-mode update
        ndr_prepaid = await client.get_ndr_by_awb(prepaid_awb)
        assert ndr_prepaid.data[0].status == "open"

        updated_rea = await client.get_shipment(reattempt_awb)
        assert updated_rea.status == "REATTEMPT_SCHEDULED"
        reattempt_events = [e for e in updated_rea.timeline if e.event == "REATTEMPT_SCHEDULED"]
        assert len(reattempt_events) == 1  # No duplicate booking

        updated_stop = await client.get_shipment(stop_awb)
        assert updated_stop.opted_out is True
