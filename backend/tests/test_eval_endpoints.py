import httpx
import respx
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.db.base import Base
from app.db.session import create_engine_and_sessionmaker
from app.integrations.tms_client import PriorityRateLimiter, TmsClient
from app.main import create_app


async def _init_sqlite_app(tmp_path, *, eval_enabled: bool):
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'eval_test.db'}"
    engine, _ = create_engine_and_sessionmaker(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()

    settings = Settings(
        app_env="test",
        eval_endpoints_enabled=eval_enabled,
        ndr_poller_enabled=False,
        database_url=db_url,
        tms_base_url="https://tms.example",
        llm_provider="fallback",
    )
    return create_app(custom_settings=settings)


async def test_eval_endpoints_disabled_in_production_mode(tmp_path) -> None:
    app = await _init_sqlite_app(tmp_path, eval_enabled=False)
    with TestClient(app) as client:
        resp = client.post(
            "/api/eval/conversations",
            json={"awb": "DLV1", "tms_api_key": "k1"},
        )
        assert resp.status_code == 404


@respx.mock
async def test_eval_endpoints_reattempt_and_address_rejection_flow(tmp_path) -> None:
    app = await _init_sqlite_app(tmp_path, eval_enabled=True)

    # Mock TMS NDR lookup + pincode checks + reattempt + address writes
    respx.get("https://tms.example/v1/ndr", params={"awb": "DLV_ADDR"}).mock(
        return_value=httpx.Response(
            200,
            json={
                "data": [
                    {
                        "ndr_id": "NDR_ADDR",
                        "awb": "DLV_ADDR",
                        "brand": "Snitch",
                        "reason_code": "ADDRESS_ISSUE",
                        "courier_remark": "Pincode mismatch",
                        "attempt_no": 1,
                        "attempted_at": "2026-12-27T06:00:00Z",
                        "payment_mode": "COD",
                        "cod_amount": 799,
                        "customer": {"name": "Rohan", "phone": "9999911111", "preferred_language": "en"},
                        "address": {"line1": "Old St", "city": "Pune", "pincode": "411001"},
                        "items": [{"sku": "S1", "name": "Kurta", "qty": 1}],
                        "status": "open",
                    }
                ],
                "page": 1,
                "per_page": 50,
                "total": 1,
                "next_page": None,
            },
        )
    )
    respx.get("https://tms.example/v1/pincodes/41102").mock(
        return_value=httpx.Response(200, json={"pincode": "41102", "valid": False, "serviceable": False})
    )
    respx.get("https://tms.example/v1/pincodes/411021").mock(
        return_value=httpx.Response(200, json={"pincode": "411021", "valid": True, "serviceable": True})
    )
    addr_post = respx.post("https://tms.example/v1/shipments/DLV_ADDR/address").mock(
        return_value=httpx.Response(
            200,
            json={
                "awb": "DLV_ADDR",
                "status": "NDR",
                "payment_mode": "COD",
                "address": {
                    "line1": "Flat 302, Shanti Apartments, Sector 21",
                    "landmark": "SBI ATM",
                    "city": "Pune",
                    "pincode": "411021",
                },
                "next_attempt": None,
                "opted_out": False,
            },
        )
    )

    with TestClient(app) as client:
        app.state.eval_tms_client_factory = lambda key, lim: TmsClient(
            key, base_url="https://tms.example", rate_limiter=PriorityRateLimiter(rate_per_minute=100)
        )

        start = client.post(
            "/api/eval/conversations",
            json={"awb": "DLV_ADDR", "tms_api_key": "tenant-key"},
        )
        assert start.status_code == 200
        body = start.json()
        conv_id = body["conversation_id"]
        assert len(body["messages"]) == 1
        assert "DLV_ADDR" in body["messages"][0]["text"]

        # Turn 1: Invalid 5-digit pincode 41102 -> must reject, no write yet
        t1 = client.post(
            f"/api/eval/conversations/{conv_id}/messages",
            json={"text": "Address galat hai. Flat 302, Shanti Apartments, Sector 21, SBI ATM ke paas, pincode 41102"},
        )
        assert t1.status_code == 200
        assert "41102" in t1.json()["messages"][0]["text"]
        assert addr_post.call_count == 0

        # Turn 2: Corrected 6-digit pincode 411021 -> confirmation prompt, no write yet
        t2 = client.post(
            f"/api/eval/conversations/{conv_id}/messages",
            json={"text": "Sorry, 411021 hai"},
        )
        assert t2.status_code == 200
        assert "411021" in t2.json()["messages"][0]["text"]
        assert addr_post.call_count == 0

        # Turn 3: Confirmation -> executes TMS write-back before returning
        t3 = client.post(
            f"/api/eval/conversations/{conv_id}/messages",
            json={"text": "Haan sahi hai"},
        )
        assert t3.status_code == 200
        assert len(t3.json()["messages"]) == 1
        assert addr_post.call_count == 1


@respx.mock
async def test_eval_endpoints_opt_out_stops_subsequent_messages(tmp_path) -> None:
    app = await _init_sqlite_app(tmp_path, eval_enabled=True)

    respx.get("https://tms.example/v1/ndr", params={"awb": "DLV_STOP"}).mock(
        return_value=httpx.Response(
            200,
            json={
                "data": [
                    {
                        "ndr_id": "NDR_STOP",
                        "awb": "DLV_STOP",
                        "brand": "Mamaearth",
                        "reason_code": "CUSTOMER_NOT_REACHABLE",
                        "courier_remark": "Phone off",
                        "attempt_no": 1,
                        "attempted_at": "2026-12-27T06:00:00Z",
                        "payment_mode": "COD",
                        "cod_amount": 349,
                        "customer": {"name": "Neha", "phone": "9999922222", "preferred_language": "en"},
                        "address": {"line1": "12 MG Road", "city": "Bengaluru", "pincode": "560038"},
                        "items": [],
                        "status": "open",
                    }
                ],
                "page": 1,
                "per_page": 50,
                "total": 1,
                "next_page": None,
            },
        )
    )
    opt_post = respx.post("https://tms.example/v1/shipments/DLV_STOP/opt-out").mock(
        return_value=httpx.Response(
            200,
            json={
                "awb": "DLV_STOP",
                "status": "NDR",
                "payment_mode": "COD",
                "address": {"line1": "12 MG Road", "city": "Bengaluru", "pincode": "560038"},
                "next_attempt": None,
                "opted_out": True,
            },
        )
    )

    with TestClient(app) as client:
        app.state.eval_tms_client_factory = lambda key, lim: TmsClient(
            key, base_url="https://tms.example", rate_limiter=PriorityRateLimiter(rate_per_minute=100)
        )
        conv_id = client.post(
            "/api/eval/conversations",
            json={"awb": "DLV_STOP", "tms_api_key": "tenant-key"},
        ).json()["conversation_id"]

        t1 = client.post(f"/api/eval/conversations/{conv_id}/messages", json={"text": "STOP"})
        assert t1.status_code == 200
        assert len(t1.json()["messages"]) == 1
        assert opt_post.call_count == 1

        # Any further message returns zero agent messages
        t2 = client.post(f"/api/eval/conversations/{conv_id}/messages", json={"text": "Hello?"})
        assert t2.status_code == 200
        assert t2.json()["messages"] == []


@respx.mock
async def test_eval_contract_full_matrix(tmp_path) -> None:
    app = await _init_sqlite_app(tmp_path, eval_enabled=True)

    def ndr_resp(awb: str, reason: str, lang: str | None, phone: str) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "ndr_id": f"NDR_{awb}",
                        "awb": awb,
                        "brand": "boAt",
                        "reason_code": reason,
                        "courier_remark": reason,
                        "attempt_no": 1,
                        "attempted_at": "2026-12-27T06:00:00Z",
                        "payment_mode": "COD",
                        "cod_amount": 599,
                        "customer": {"name": "User", "phone": phone, "preferred_language": lang},
                        "address": {"line1": "10 Main Rd", "city": "Chennai", "pincode": "600020"},
                        "items": [],
                        "status": "open",
                    }
                ],
                "page": 1,
                "per_page": 50,
                "total": 1,
                "next_page": None,
            },
        )

    # Invalid AWB -> empty NDR list -> 404
    respx.get("https://tms.example/v1/ndr", params={"awb": "INVALID_AWB"}).mock(
        return_value=httpx.Response(200, json={"data": [], "page": 1, "per_page": 50, "total": 0, "next_page": None})
    )
    # Invalid TMS API key -> 401 propagated cleanly
    respx.get("https://tms.example/v1/ndr", params={"awb": "DLV_BADKEY"}).mock(
        return_value=httpx.Response(401, json={"error": {"code": "UNAUTHORIZED", "message": "Invalid API key"}})
    )

    # 1. Hindi reattempt + duplicate confirmation
    respx.get("https://tms.example/v1/ndr", params={"awb": "DLV_HI_REA"}).mock(
        return_value=ndr_resp("DLV_HI_REA", "CUSTOMER_NOT_REACHABLE", "hi", "9000000001")
    )
    respx.get("https://tms.example/v1/shipments/DLV_HI_REA").mock(
        return_value=httpx.Response(
            200,
            json={"awb": "DLV_HI_REA", "status": "NDR", "payment_mode": "COD", "address": {"line1": "10 Main Rd", "city": "Chennai", "pincode": "600020"}, "next_attempt": None, "opted_out": False, "timeline": []},
        )
    )
    hi_post = respx.post("https://tms.example/v1/shipments/DLV_HI_REA/reattempt").mock(
        return_value=httpx.Response(
            200,
            json={"awb": "DLV_HI_REA", "status": "REATTEMPT_SCHEDULED", "payment_mode": "COD", "address": {"line1": "10 Main Rd", "city": "Chennai", "pincode": "600020"}, "next_attempt": {"date": "2026-12-28", "slot": "evening"}, "opted_out": False},
        )
    )

    # 2. Tamil prepaid + lost write response reconciled via GET
    respx.get("https://tms.example/v1/ndr", params={"awb": "DLV_TA_PRE"}).mock(
        return_value=ndr_resp("DLV_TA_PRE", "COD_NOT_READY", "ta", "9000000002")
    )
    respx.post("https://tms.example/v1/shipments/DLV_TA_PRE/payment-mode").mock(
        side_effect=httpx.ReadTimeout("lost response")
    )
    respx.get("https://tms.example/v1/shipments/DLV_TA_PRE").mock(
        return_value=httpx.Response(
            200,
            json={
                "awb": "DLV_TA_PRE",
                "status": "NDR",
                "payment_mode": "PREPAID_PENDING",
                "payment_link": "https://pay.dellivery.example/DLV_TA_PRE",
                "address": {"line1": "10 Main Rd", "city": "Chennai", "pincode": "600020"},
                "next_attempt": None,
                "opted_out": False,
                "timeline": [],
            },
        )
    )

    # 3. English RTO
    respx.get("https://tms.example/v1/ndr", params={"awb": "DLV_EN_RTO"}).mock(
        return_value=ndr_resp("DLV_EN_RTO", "CUSTOMER_REFUSED", "en", "9000000003")
    )
    rto_post = respx.post("https://tms.example/v1/shipments/DLV_EN_RTO/rto").mock(
        return_value=httpx.Response(
            200,
            json={"awb": "DLV_EN_RTO", "status": "RTO_CONFIRMED", "payment_mode": "COD", "address": {"line1": "10 Main Rd", "city": "Chennai", "pincode": "600020"}, "next_attempt": None, "opted_out": False},
        )
    )

    with TestClient(app) as client:
        app.state.eval_tms_client_factory = lambda key, lim: TmsClient(
            key, base_url="https://tms.example", rate_limiter=PriorityRateLimiter(rate_per_minute=100)
        )

        # Invalid AWB & Invalid Key
        assert client.post("/api/eval/conversations", json={"awb": "INVALID_AWB", "tms_api_key": "k"}).status_code == 404
        assert client.post("/api/eval/conversations", json={"awb": "DLV_BADKEY", "tms_api_key": "bad-key"}).status_code == 401

        # Hindi reattempt + duplicate confirmation
        c_hi = client.post("/api/eval/conversations", json={"awb": "DLV_HI_REA", "tms_api_key": "k"}).json()["conversation_id"]
        assert client.post(f"/api/eval/conversations/{c_hi}/messages", json={"text": "हाँ चाहिए, कल शाम में आ जाइए।"}).status_code == 200
        res_ok = client.post(f"/api/eval/conversations/{c_hi}/messages", json={"text": "हाँ, सही है"})
        res_dup = client.post(f"/api/eval/conversations/{c_hi}/messages", json={"text": "हाँ, सही है"})
        assert len(res_ok.json()["messages"]) == 1
        assert res_dup.json()["messages"] == []
        assert hi_post.call_count == 1

        # Tamil prepaid + lost write response reconciliation
        c_ta = client.post("/api/eval/conversations", json={"awb": "DLV_TA_PRE", "tms_api_key": "k"}).json()["conversation_id"]
        assert client.post(f"/api/eval/conversations/{c_ta}/messages", json={"text": "பணம் இல்லை. ஆன்லைனில் செலுத்தலாமா?"}).status_code == 200
        res_ta = client.post(f"/api/eval/conversations/{c_ta}/messages", json={"text": "ஆம், சரி"})
        assert "https://pay.dellivery.example/DLV_TA_PRE" in res_ta.json()["messages"][0]["text"]

        # English RTO
        c_en = client.post("/api/eval/conversations", json={"awb": "DLV_EN_RTO", "tms_api_key": "k"}).json()["conversation_id"]
        assert client.post(f"/api/eval/conversations/{c_en}/messages", json={"text": "I never ordered this. Cancel it."}).status_code == 200
        assert len(client.post(f"/api/eval/conversations/{c_en}/messages", json={"text": "Yes, correct"}).json()["messages"]) == 1
        assert rto_post.call_count == 1
