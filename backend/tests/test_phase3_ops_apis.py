import httpx
import respx
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.time import utc_now
from app.db.base import Base
from app.db.session import create_engine_and_sessionmaker
from app.integrations.tms_client import PriorityRateLimiter, TmsClient
from app.main import create_app


async def _build_ops_app(tmp_path):
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'phase3_ops.db'}"
    engine, session_factory = create_engine_and_sessionmaker(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()

    settings = Settings(
        app_env="test",
        eval_endpoints_enabled=True,
        ndr_poller_enabled=False,
        reminder_worker_enabled=False,
        database_url=db_url,
        tms_base_url="https://tms.example",
        tms_api_key="ops-test-key",
        llm_provider="fallback",
        estimated_rto_cost_inr=200.0,
    )
    app = create_app(custom_settings=settings)
    return app, session_factory


def _ndr_payload(awb: str, reason: str, brand: str, city: str, phone: str, lang: str = "en") -> dict:
    return {
        "data": [
            {
                "ndr_id": f"NDR_{awb}",
                "awb": awb,
                "brand": brand,
                "reason_code": reason,
                "courier_remark": reason,
                "attempt_no": 1,
                "attempted_at": utc_now().isoformat(),
                "payment_mode": "COD",
                "cod_amount": 850,
                "customer": {"name": "Customer", "phone": phone, "preferred_language": lang},
                "address": {"line1": "22 Park St", "city": city, "pincode": "560038"},
                "items": [{"sku": "SKU1", "name": "Kurta", "qty": 1}],
                "status": "open",
            }
        ],
        "page": 1,
        "per_page": 50,
        "total": 1,
        "next_page": None,
    }


def _shp_payload(awb: str, status: str = "NDR", payment_mode: str = "COD", next_attempt=None) -> dict:
    return {
        "awb": awb,
        "brand": "Bewakoof",
        "status": status,
        "payment_mode": payment_mode,
        "cod_amount": 850,
        "address": {"line1": "22 Park St", "city": "Bengaluru", "pincode": "560038"},
        "next_attempt": next_attempt,
        "payment_link": f"https://pay.dellivery.example/{awb}" if payment_mode == "PREPAID_PENDING" else None,
        "opted_out": False,
        "timeline": [],
    }


@respx.mock
async def test_ops_metrics_filters_timeline_takeover_and_brands(tmp_path) -> None:
    app, _ = await _build_ops_app(tmp_path)

    # 1. Rescued via reattempt (DLV_RESCUE)
    respx.get("https://tms.example/v1/ndr", params={"awb": "DLV_RESCUE"}).mock(
        return_value=httpx.Response(200, json=_ndr_payload("DLV_RESCUE", "CUSTOMER_NOT_REACHABLE", "Bewakoof", "Bengaluru", "9876543210", "en"))
    )
    respx.get("https://tms.example/v1/shipments/DLV_RESCUE").mock(
        return_value=httpx.Response(200, json=_shp_payload("DLV_RESCUE"))
    )
    respx.post("https://tms.example/v1/shipments/DLV_RESCUE/reattempt").mock(
        return_value=httpx.Response(
            200,
            json=_shp_payload("DLV_RESCUE", status="REATTEMPT_SCHEDULED", next_attempt={"date": "2026-12-28", "slot": "morning"}),
        )
    )

    # 2. RTO confirmed (DLV_RTO)
    respx.get("https://tms.example/v1/ndr", params={"awb": "DLV_RTO"}).mock(
        return_value=httpx.Response(200, json=_ndr_payload("DLV_RTO", "CUSTOMER_REFUSED", "Plum", "Mumbai", "9876500001", "hinglish"))
    )
    respx.post("https://tms.example/v1/shipments/DLV_RTO/rto").mock(
        return_value=httpx.Response(200, json=_shp_payload("DLV_RTO", status="RTO_CONFIRMED"))
    )

    # 3. Human takeover + release (DLV_OPS)
    respx.get("https://tms.example/v1/ndr", params={"awb": "DLV_OPS"}).mock(
        return_value=httpx.Response(200, json=_ndr_payload("DLV_OPS", "COD_NOT_READY", "boAt", "Delhi", "9876500002", "en"))
    )
    respx.post("https://tms.example/v1/shipments/DLV_OPS/payment-mode").mock(
        return_value=httpx.Response(200, json=_shp_payload("DLV_OPS", payment_mode="PREPAID_PENDING"))
    )

    with TestClient(app) as client:
        app.state.eval_tms_client_factory = lambda key, lim: TmsClient(
            key, base_url="https://tms.example", rate_limiter=PriorityRateLimiter(rate_per_minute=100)
        )

        # Complete rescue on DLV_RESCUE via /api/ops/chat/*
        s1 = client.post("/api/ops/chat/start", json={"awb": "DLV_RESCUE"}).json()
        c1 = s1["conversation_id"]
        client.post(f"/api/ops/chat/{c1}/messages", json={"text": "Deliver tomorrow morning please"})
        client.post(f"/api/ops/chat/{c1}/messages", json={"text": "Yes, correct"})

        # Complete RTO on DLV_RTO
        s2 = client.post("/api/ops/chat/start", json={"awb": "DLV_RTO"}).json()
        c2 = s2["conversation_id"]
        client.post(f"/api/ops/chat/{c2}/messages", json={"text": "Maine order hi nahi kiya. Cancel karo"})
        client.post(f"/api/ops/chat/{c2}/messages", json={"text": "Haan sahi hai"})

        # Start DLV_OPS -> test human takeover, AI suppression, operator message, and release
        s3 = client.post("/api/ops/chat/start", json={"awb": "DLV_OPS"}).json()
        c3 = s3["conversation_id"]

        tk = client.post(f"/api/ops/conversations/{c3}/takeover", json={"operator_id": "fatima@dellivery.in"})
        assert tk.status_code == 200
        assert tk.json()["human_takeover"] is True
        assert tk.json()["assigned_operator"] == "fatima@dellivery.in"
        assert tk.json()["takeover_at"] is not None

        # Incoming customer turn during takeover -> persisted, AI stays silent!
        during_tk = client.post(f"/api/ops/chat/{c3}/messages", json={"text": "Can I pay online?"})
        assert during_tk.status_code == 200
        assert during_tk.json()["replies"] == []

        # Operator sends reply -> appears in timeline
        op_msg = client.post(
            f"/api/ops/conversations/{c3}/messages",
            json={"operator_id": "fatima@dellivery.in", "text": "Hi, Fatima here—I can help with UPI."},
        )
        assert op_msg.status_code == 200
        senders = [m["sender"] for m in op_msg.json()["messages"]]
        assert "CUSTOMER" in senders
        assert "HUMAN" in senders
        assert "SYSTEM" in senders

        # Verify metrics while DLV_OPS is under human intervention
        m1 = client.get("/api/ops/metrics").json()
        assert m1["total_ndr_shipments"] == 3
        assert m1["customers_contacted"] == 3
        assert m1["rescued_shipments"] == 1
        assert m1["rto_confirmed"] == 1
        assert m1["successfully_resolved"] == 2
        assert m1["pending_human_intervention"] == 1
        assert m1["rescued_percentage"] == 33.33
        assert m1["estimated_rto_cost_avoided_inr"] == 200.0
        assert m1["estimated_rto_savings_is_estimate"] is True

        # Release back to AI -> AI resumes handling customer turns
        rel = client.post(f"/api/ops/conversations/{c3}/release", json={"operator_id": "fatima@dellivery.in"})
        assert rel.status_code == 200
        assert rel.json()["human_takeover"] is False
        assert rel.json()["released_at"] is not None

        after_rel = client.post(f"/api/ops/chat/{c3}/messages", json={"text": "Send me a UPI link"})
        assert len(after_rel.json()["replies"]) == 1

        # Verify shipment filters, pagination, and masked PII (no full phone exposed)
        q_all = client.get("/api/ops/shipments?page=1&per_page=2").json()
        assert q_all["total"] == 3
        assert q_all["total_pages"] == 2
        assert len(q_all["items"]) == 2
        for item in q_all["items"]:
            assert "9876543210" not in str(item)
            assert item["customer_identifier"].startswith("******")

        q_brand = client.get("/api/ops/shipments?brand=Bewakoof&reason_code=CUSTOMER_NOT_REACHABLE").json()
        assert q_brand["total"] == 1
        assert q_brand["items"][0]["awb"] == "DLV_RESCUE"

        q_search = client.get("/api/ops/shipments?search_awb=DLV_RTO").json()
        assert q_search["total"] == 1
        assert q_search["items"][0]["awb"] == "DLV_RTO"

        # Verify chronological timeline ordering on DLV_RESCUE & DLV_OPS
        tl_rescue = client.get("/api/ops/shipments/DLV_RESCUE/timeline").json()
        keys_rescue = [e["event_key"] for e in tl_rescue["entries"]]
        assert "NDR_CREATED" in keys_rescue
        assert "TMS_WRITE_SUCCEEDED_REATTEMPT" in keys_rescue
        timestamps = [e["timestamp"] for e in tl_rescue["entries"]]
        assert timestamps == sorted(timestamps)

        tl_ops = client.get("/api/ops/shipments/DLV_OPS/timeline").json()
        keys_ops = [e["event_key"] for e in tl_ops["entries"]]
        assert "HUMAN_TAKEOVER" in keys_ops
        assert "HUMAN_RELEASED" in keys_ops
        assert "MESSAGE_HUMAN" in keys_ops

        # Verify brand configs & safety policies
        brands = client.get("/api/ops/brands").json()
        assert len(brands) >= 3
        updated_brand = client.put(
            "/api/ops/brands/Bewakoof",
            json={
                "tone": "friendly",
                "supported_languages": ["en", "hinglish"],
                "allowed_actions": ["reattempt", "address_update"],
                "reminder_enabled": True,
                "reminder_after_seconds": 900,
            },
        )
        assert updated_brand.status_code == 200
        assert updated_brand.json()["tone"] == "friendly"
        assert len(updated_brand.json()["mandatory_safety_policies"]) >= 4
