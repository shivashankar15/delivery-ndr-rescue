import json
import uuid

import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.integrations import (
    RequestPriority,
    RustGatewayTmsClient,
    TmsAmbiguousWriteError,
    TmsAuthError,
    TmsClient,
    TmsGatewayPort,
    TmsGatewayPreSendError,
    TmsRateLimitError,
    TmsTransientError,
    TmsValidationError,
    build_tms_client,
)
from app.models import Conversation, ConversationState, OutboxStatus, Shipment, TmsWriteOutbox
from app.services.outbox_service import OutboxService
from app.workers.ndr_poller import NdrPoller


def _shipment_json(
    awb: str = "DLV900",
    status: str = "NDR",
    *,
    next_attempt: dict | None = None,
    payment_mode: str = "COD",
    payment_link: str | None = None,
    opted_out: bool = False,
) -> dict:
    return {
        "awb": awb,
        "brand": "Wakefit",
        "status": status,
        "payment_mode": payment_mode,
        "cod_amount": 499,
        "address": {
            "line1": "22 Residency Rd",
            "landmark": "Metro Gate",
            "city": "Bengaluru",
            "pincode": "560038",
        },
        "next_attempt": next_attempt,
        "payment_link": payment_link,
        "opted_out": opted_out,
        "timeline": [],
    }


def _ndr_json(awb: str = "DLV900", ndr_id: str = "NDR900") -> dict:
    return {
        "data": [
            {
                "ndr_id": ndr_id,
                "awb": awb,
                "brand": "Wakefit",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "courier_remark": "No reply",
                "attempt_no": 1,
                "attempted_at": "2026-12-27T08:00:00Z",
                "payment_mode": "COD",
                "cod_amount": 499,
                "customer": {"name": "Asha", "phone": "9876543210", "preferred_language": "en"},
                "address": {"line1": "22 Residency Rd", "landmark": "Metro Gate", "city": "Bengaluru", "pincode": "560038"},
                "items": [{"sku": "SKU1", "name": "Mattress", "qty": 1}],
                "status": "open",
            }
        ],
        "page": 1,
        "per_page": 50,
        "total": 1,
        "next_page": None,
    }


async def _seed_shipment(session: AsyncSession, awb: str = "DLV900") -> Shipment:
    shp = Shipment(
        awb=awb,
        brand="Wakefit",
        payment_mode="COD",
        cod_amount=499,
        tms_status="NDR",
        address_line1="22 Residency Rd",
        address_city="Bengaluru",
        address_pincode="560038",
        items_json=[],
    )
    session.add(shp)
    await session.commit()
    return shp


def test_gateway_mode_factory_and_production_validation() -> None:
    py_settings = Settings(tms_gateway_mode="python")
    py_client = build_tms_client("tenant-key-1", settings=py_settings)
    assert isinstance(py_client, TmsClient)
    assert isinstance(py_client, TmsGatewayPort)

    rust_settings = Settings(
        tms_gateway_mode="rust",
        tms_gateway_url="http://127.0.0.1:8080",
        gateway_shared_secret="shared-secret-token-1234",
    )
    rust_client = build_tms_client("tenant-key-1", settings=rust_settings)
    assert isinstance(rust_client, RustGatewayTmsClient)
    assert isinstance(rust_client, TmsGatewayPort)

    # Production requires non-default shared secret when Rust gateway mode is active
    bad_prod = Settings(
        app_env="production",
        eval_endpoints_enabled=False,
        ops_api_key="ops-secret-1234567890",
        pii_hash_salt="prod-salt-1234567890",
        cors_origins="https://ops.example.com",
        tms_gateway_mode="rust",
        gateway_shared_secret="short",
    )
    with pytest.raises(RuntimeError, match="GATEWAY_SHARED_SECRET"):
        bad_prod.validate_production_safety()


@respx.mock
async def test_all_eight_gateway_operations_headers_and_idempotency_preservation() -> None:
    gw_url = "http://tms-gateway.test:8080"
    seen_headers: list[httpx.Headers] = []

    def capture(resp: httpx.Response):
        def _handler(req: httpx.Request) -> httpx.Response:
            seen_headers.append(req.headers)
            return resp
        return _handler

    respx.get(f"{gw_url}/internal/v1/ndr", params={"status": "open", "page": "1", "per_page": "50"}).mock(
        side_effect=capture(httpx.Response(200, json=_ndr_json("DLV801", "NDR801")))
    )
    respx.get(f"{gw_url}/internal/v1/shipments/DLV801").mock(
        side_effect=capture(httpx.Response(200, json=_shipment_json("DLV801")))
    )
    respx.get(f"{gw_url}/internal/v1/pincodes/560038").mock(
        side_effect=capture(httpx.Response(200, json={"pincode": "560038", "valid": True, "serviceable": True}))
    )
    respx.post(f"{gw_url}/internal/v1/shipments/DLV801/reattempt").mock(
        side_effect=capture(
            httpx.Response(
                200,
                json=_shipment_json(
                    "DLV801",
                    "REATTEMPT_SCHEDULED",
                    next_attempt={"date": "2026-12-28", "slot": "morning"},
                ),
            )
        )
    )
    respx.post(f"{gw_url}/internal/v1/shipments/DLV801/address").mock(
        side_effect=capture(httpx.Response(200, json=_shipment_json("DLV801")))
    )
    respx.post(f"{gw_url}/internal/v1/shipments/DLV801/payment-mode").mock(
        side_effect=capture(
            httpx.Response(
                200,
                json=_shipment_json("DLV801", payment_mode="PREPAID_PENDING", payment_link="https://pay.test/1"),
            )
        )
    )
    respx.post(f"{gw_url}/internal/v1/shipments/DLV801/rto").mock(
        side_effect=capture(httpx.Response(200, json=_shipment_json("DLV801", "RTO_CONFIRMED")))
    )
    respx.post(f"{gw_url}/internal/v1/shipments/DLV801/opt-out").mock(
        side_effect=capture(httpx.Response(200, json=_shipment_json("DLV801", opted_out=True)))
    )

    async with RustGatewayTmsClient(
        "tenant-live-key",
        gateway_url=gw_url,
        shared_secret="gw-secret-1234567890",
    ) as client:
        page = await client.get_ndr_page(status="open", page=1, per_page=50, priority=RequestPriority.LOW)
        assert page.data[0].awb == "DLV801"
        assert seen_headers[-1]["x-request-priority"] == "low"

        shp = await client.get_shipment("DLV801")
        assert shp.status == "NDR"
        assert seen_headers[-1]["x-request-priority"] == "high"

        pin = await client.check_pincode("560038")
        assert pin.serviceable is True

        reattempt = await client.schedule_reattempt(
            "DLV801", date_iso="2026-12-28", slot="morning", note="ok", idempotency_key="idem-reattempt-1"
        )
        assert reattempt.status == "REATTEMPT_SCHEDULED"
        assert seen_headers[-1]["idempotency-key"] == "idem-reattempt-1"

        await client.update_address(
            "DLV801", line1="Flat 9", landmark="Gate 2", city="Bengaluru", pincode="560038", idempotency_key="idem-addr-2"
        )
        assert seen_headers[-1]["idempotency-key"] == "idem-addr-2"

        prepaid = await client.switch_to_prepaid("DLV801", idempotency_key="idem-pay-3")
        assert prepaid.payment_link == "https://pay.test/1"
        assert seen_headers[-1]["idempotency-key"] == "idem-pay-3"

        rto = await client.confirm_rto("DLV801", reason="Never ordered", idempotency_key="idem-rto-4")
        assert rto.status == "RTO_CONFIRMED"
        assert seen_headers[-1]["idempotency-key"] == "idem-rto-4"

        opt = await client.opt_out("DLV801", idempotency_key="idem-stop-5")
        assert opt.opted_out is True
        assert seen_headers[-1]["idempotency-key"] == "idem-stop-5"

    for hdr in seen_headers:
        assert hdr["x-gateway-token"] == "gw-secret-1234567890"
        assert hdr["x-tms-api-key"] == "tenant-live-key"
        assert int(hdr["x-request-deadline-ms"]) > 0


@respx.mock
async def test_gateway_error_mappings_auth_rate_limit_presend_and_ambiguity() -> None:
    gw_url = "http://tms-gateway.test:8080"

    # 1. Gateway auth failure (401)
    respx.get(f"{gw_url}/internal/v1/shipments/DLV_AUTH1").mock(
        return_value=httpx.Response(
            401,
            json={
                "error": {
                    "category": "GATEWAY_AUTH",
                    "code": "INVALID_GATEWAY_TOKEN",
                    "message": "Invalid X-Gateway-Token",
                    "upstream_status": None,
                    "pre_send": True,
                    "retryable": False,
                    "retry_after_seconds": None,
                }
            },
        )
    )
    # 2. Upstream auth failure (403)
    respx.get(f"{gw_url}/internal/v1/shipments/DLV_AUTH2").mock(
        return_value=httpx.Response(
            403,
            json={
                "error": {
                    "category": "UPSTREAM_AUTH",
                    "code": "UPSTREAM_AUTH_FAILED",
                    "message": "Upstream TMS rejected key",
                    "upstream_status": 403,
                    "pre_send": False,
                    "retryable": False,
                    "retry_after_seconds": None,
                }
            },
        )
    )
    # 3. 429 with unshortened Retry-After: 90
    respx.post(f"{gw_url}/internal/v1/shipments/DLV_429/opt-out").mock(
        return_value=httpx.Response(
            429,
            headers={"Retry-After": "90"},
            json={
                "error": {
                    "category": "RATE_LIMITED",
                    "code": "RATE_LIMITED",
                    "message": "Upstream TMS rate limit active; retry after 90s",
                    "upstream_status": 429,
                    "pre_send": True,
                    "retryable": True,
                    "retry_after_seconds": 90,
                }
            },
        )
    )
    # 4. Pre-send connect error to Rust
    respx.post(f"{gw_url}/internal/v1/shipments/DLV_CONN/opt-out").mock(
        side_effect=httpx.ConnectError("Connection refused")
    )
    # 5. Gateway draining (pre_send=True)
    respx.post(f"{gw_url}/internal/v1/shipments/DLV_DRAIN/opt-out").mock(
        return_value=httpx.Response(
            503,
            json={
                "error": {
                    "category": "GATEWAY_DRAINING",
                    "code": "GATEWAY_DRAINING",
                    "message": "Draining",
                    "upstream_status": None,
                    "pre_send": True,
                    "retryable": True,
                    "retry_after_seconds": None,
                }
            },
        )
    )
    # 6. Post-send ReadTimeout waiting on Rust -> AMBIGUOUS_WRITE
    post_timeout_route = respx.post(f"{gw_url}/internal/v1/shipments/DLV_TIMEOUT/rto").mock(
        side_effect=httpx.ReadTimeout("Timed out after send")
    )
    # 7. Validation 422
    respx.post(f"{gw_url}/internal/v1/shipments/DLV_SUN/reattempt").mock(
        return_value=httpx.Response(
            422,
            json={
                "error": {
                    "category": "VALIDATION",
                    "code": "SUNDAY",
                    "message": "No deliveries on Sunday",
                    "upstream_status": 422,
                    "pre_send": False,
                    "retryable": False,
                    "retry_after_seconds": None,
                }
            },
        )
    )

    async with RustGatewayTmsClient("key-1", gateway_url=gw_url, shared_secret="sec-1") as client:
        with pytest.raises(TmsAuthError) as exc1:
            await client.get_shipment("DLV_AUTH1")
        assert exc1.value.error_code == "INVALID_GATEWAY_TOKEN"
        assert exc1.value.pre_send is True

        with pytest.raises(TmsAuthError) as exc2:
            await client.get_shipment("DLV_AUTH2")
        assert exc2.value.error_code == "UPSTREAM_AUTH_FAILED"

        with pytest.raises(TmsRateLimitError) as exc_rl:
            await client.opt_out("DLV_429", idempotency_key="k1")
        assert exc_rl.value.retry_after_seconds == 90
        assert exc_rl.value.pre_send is True

        with pytest.raises(TmsGatewayPreSendError) as exc_conn:
            await client.opt_out("DLV_CONN", idempotency_key="k2")
        assert exc_conn.value.pre_send is True
        assert isinstance(exc_conn.value, TmsTransientError)

        with pytest.raises(TmsGatewayPreSendError) as exc_drain:
            await client.opt_out("DLV_DRAIN", idempotency_key="k3")
        assert exc_drain.value.error_code == "GATEWAY_DRAINING"
        assert exc_drain.value.pre_send is True

        with pytest.raises(TmsAmbiguousWriteError):
            await client.confirm_rto("DLV_TIMEOUT", reason="No", idempotency_key="k4")
        # Python client NEVER retries writes independently
        assert post_timeout_route.call_count == 1

        with pytest.raises(TmsValidationError) as exc_val:
            await client.schedule_reattempt(
                "DLV_SUN", date_iso="2026-12-27", slot="morning", note="ok", idempotency_key="k5"
            )
        assert exc_val.value.error_code == "SUNDAY"


@respx.mock
async def test_outbox_reconciliation_with_rust_gateway_preserves_key_and_no_false_success(
    db_session: AsyncSession,
) -> None:
    gw_url = "http://tms-gateway.test:8080"
    await _seed_shipment(db_session, "DLV950")
    await _seed_shipment(db_session, "DLV951")

    seen_keys: list[str] = []

    def _reattempt_post(req: httpx.Request) -> httpx.Response:
        seen_keys.append(req.headers["idempotency-key"])
        # First write suffers pre-send connect error; second succeeds cleanly!
        if len(seen_keys) == 1:
            raise httpx.ConnectError("Gateway unreachable pre-send")
        return httpx.Response(
            200,
            json=_shipment_json(
                "DLV950",
                "REATTEMPT_SCHEDULED",
                next_attempt={"date": "2026-12-28", "slot": "morning"},
            ),
        )

    # Pre-write GET for DLV950 twice -> NDR
    respx.get(f"{gw_url}/internal/v1/shipments/DLV950").mock(
        return_value=httpx.Response(200, json=_shipment_json("DLV950", "NDR"))
    )
    post_950 = respx.post(f"{gw_url}/internal/v1/shipments/DLV950/reattempt").mock(
        side_effect=_reattempt_post
    )

    # DLV951: POST returns 502 AMBIGUOUS_WRITE from Rust -> Python reconciles via GET and sees RTO_CONFIRMED
    post_951 = respx.post(f"{gw_url}/internal/v1/shipments/DLV951/rto").mock(
        return_value=httpx.Response(
            502,
            json={
                "error": {
                    "category": "AMBIGUOUS_WRITE",
                    "code": "WRITE_UPSTREAM_5XX",
                    "message": "Upstream returned 500 on write",
                    "upstream_status": 500,
                    "pre_send": False,
                    "retryable": False,
                    "retry_after_seconds": None,
                }
            },
        )
    )
    respx.get(f"{gw_url}/internal/v1/shipments/DLV951").mock(
        return_value=httpx.Response(200, json=_shipment_json("DLV951", "RTO_CONFIRMED"))
    )

    async with RustGatewayTmsClient("key-outbox", gateway_url=gw_url, shared_secret="sec-outbox") as client:
        svc = OutboxService(db_session, client)

        # 1. Pre-send connect failure leaves outbox PENDING (never false SUCCEEDED)
        ob1, shp1 = await svc.execute_write(
            awb="DLV950",
            ndr_id="NDR950",
            conversation_id=None,
            action_type="reattempt",
            payload={"date": "2026-12-28", "slot": "morning", "note": "ok"},
        )
        assert shp1 is None
        assert ob1.status == OutboxStatus.PENDING.value
        first_key = ob1.idempotency_key

        # 2. Recovery sweep retries same operation using exact same Idempotency-Key -> SUCCEEDED!
        recovered = await svc.reconcile_pending_outbox()
        assert recovered == 1
        await db_session.refresh(ob1)
        assert ob1.status == OutboxStatus.SUCCEEDED.value
        assert post_950.call_count == 2
        assert seen_keys == [first_key, first_key]

        # 3. Post-send 502 AMBIGUOUS_WRITE triggers GET reconciliation and confirms landed RTO
        ob2, shp2 = await svc.execute_write(
            awb="DLV951",
            ndr_id="NDR951",
            conversation_id=None,
            action_type="rto",
            payload={"reason": "Refused"},
        )
        assert post_951.call_count == 1
        assert ob2.status == OutboxStatus.SUCCEEDED.value
        assert shp2 is not None and shp2.status == "RTO_CONFIRMED"


@respx.mock
async def test_ndr_poller_routes_through_rust_gateway(db_session_factory) -> None:
    gw_url = "http://tms-gateway.test:8080"
    respx.get(
        f"{gw_url}/internal/v1/ndr",
        params={"status": "open", "page": "1", "per_page": "50"},
    ).mock(return_value=httpx.Response(200, json=_ndr_json("DLV_POLL1", "NDR_POLL1")))

    async with RustGatewayTmsClient("key-poll", gateway_url=gw_url, shared_secret="sec-poll") as client:
        poller = NdrPoller(db_session_factory, client)
        stats = await poller.poll_once()

    assert stats.pages_fetched == 1
    assert stats.new_events == 1


@respx.mock
async def test_eval_endpoint_routes_through_rust_gateway_when_enabled(tmp_path) -> None:
    from fastapi.testclient import TestClient

    from app.db.base import Base
    from app.db.session import create_engine_and_sessionmaker
    from app.main import create_app

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'rust_eval.db'}"
    engine, _ = create_engine_and_sessionmaker(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()

    gw_url = "http://tms-gateway.test:8080"
    respx.get(f"{gw_url}/internal/v1/ndr", params={"awb": "DLV_E2E_RUST"}).mock(
        return_value=httpx.Response(200, json=_ndr_json("DLV_E2E_RUST", "NDR_E2E_RUST"))
    )
    respx.get(f"{gw_url}/internal/v1/shipments/DLV_E2E_RUST").mock(
        return_value=httpx.Response(200, json=_shipment_json("DLV_E2E_RUST", "NDR"))
    )
    post_reattempt = respx.post(
        f"{gw_url}/internal/v1/shipments/DLV_E2E_RUST/reattempt"
    ).mock(
        return_value=httpx.Response(
            200,
            json=_shipment_json(
                "DLV_E2E_RUST",
                "REATTEMPT_SCHEDULED",
                next_attempt={"date": "2026-12-28", "slot": "morning"},
            ),
        )
    )

    settings = Settings(
        app_env="test",
        eval_endpoints_enabled=True,
        ndr_poller_enabled=False,
        reminder_worker_enabled=False,
        database_url=db_url,
        llm_provider="fallback",
        tms_gateway_mode="rust",
        tms_gateway_url=gw_url,
        gateway_shared_secret="rust-eval-shared-secret-1234",
    )
    app = create_app(custom_settings=settings)
    with TestClient(app) as client:
        r_start = client.post(
            "/api/eval/conversations",
            json={"awb": "DLV_E2E_RUST", "tms_api_key": "eval-tenant-key-99"},
        )
        assert r_start.status_code == 200
        data = r_start.json()
        assert data["messages"]
        cid = data["conversation_id"]

        r_turn1 = client.post(
            f"/api/eval/conversations/{cid}/messages",
            json={"text": "Deliver tomorrow morning"},
        )
        assert r_turn1.status_code == 200

        r_turn2 = client.post(
            f"/api/eval/conversations/{cid}/messages",
            json={"text": "Yes confirm"},
        )
        assert r_turn2.status_code == 200

    assert post_reattempt.call_count == 1
    sent_req = post_reattempt.calls[0].request
    assert sent_req.headers["x-gateway-token"] == "rust-eval-shared-secret-1234"
    assert sent_req.headers["x-tms-api-key"] == "eval-tenant-key-99"
    assert sent_req.headers["idempotency-key"]


@respx.mock
async def test_python_readyz_independent_of_temporary_tms_outage(tmp_path) -> None:
    from fastapi.testclient import TestClient

    from app.db.base import Base
    from app.db.session import create_engine_and_sessionmaker
    from app.main import create_app

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'readyz_test.db'}"
    engine, _ = create_engine_and_sessionmaker(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()

    # 1. Python mode: temporary TMS 500 does NOT fail Python /readyz with 503
    respx.get("https://tms.outage.local/").mock(return_value=httpx.Response(500))
    py_app = create_app(
        custom_settings=Settings(
            app_env="test",
            database_url=db_url,
            ndr_poller_enabled=False,
            reminder_worker_enabled=False,
            tms_base_url="https://tms.outage.local",
            tms_gateway_mode="python",
        )
    )
    with TestClient(py_app) as client:
        rz = client.get("/readyz")
        assert rz.status_code == 200
        assert rz.json()["status"] == "ready"
        assert rz.json()["tms"] == "degraded"

    # 2. Rust mode: Rust /readyz=200 (even with upstream degraded) keeps Python /readyz=200;
    # unreachable Rust gateway turns Python /readyz=503.
    gw_url = "http://tms-gateway.readyz:8080"
    respx.get(f"{gw_url}/readyz").mock(
        return_value=httpx.Response(
            200, json={"status": "ready", "upstream_tms_status": "degraded"}
        )
    )
    rs_app = create_app(
        custom_settings=Settings(
            app_env="test",
            database_url=db_url,
            ndr_poller_enabled=False,
            reminder_worker_enabled=False,
            tms_gateway_mode="rust",
            tms_gateway_url=gw_url,
            gateway_shared_secret="readyz-secret-123456",
        )
    )
    with TestClient(rs_app) as client:
        rz = client.get("/readyz")
        assert rz.status_code == 200
        assert rz.json()["tms_gateway"] == "ok"
        assert rz.json()["tms"] == "degraded"

    respx.get(f"{gw_url}/readyz").mock(side_effect=httpx.ConnectError("Rust down"))
    with TestClient(rs_app) as client:
        rz_down = client.get("/readyz")
        assert rz_down.status_code == 503
        assert rz_down.json()["tms_gateway"] == "unreachable"


async def test_cross_process_python_to_live_rust_gateway_binary(tmp_path) -> None:
    import os
    import pathlib
    import socket
    import subprocess
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from fastapi.testclient import TestClient

    from app.db.base import Base
    from app.db.session import create_engine_and_sessionmaker
    from app.main import create_app

    repo_root = pathlib.Path(__file__).resolve().parents[2]
    rust_bin = repo_root / "tms-gateway" / "target" / "release" / (
        "tms-gateway.exe" if os.name == "nt" else "tms-gateway"
    )
    if not rust_bin.exists():
        pytest.skip(f"Rust release binary not built at {rust_bin}")

    def _free_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])

    tms_port = _free_port()
    gw_port = _free_port()

    captured_calls: list[tuple[str, str, str | None]] = []
    shipments_state: dict[str, dict] = {
        "DLVXPROC1": _shipment_json("DLVXPROC1", "NDR"),
        "DLVXPROC2": _shipment_json("DLVXPROC2", "NDR"),
    }

    class _MockTmsHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _send_json(self, status: int, body: dict) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            idem = self.headers.get("Idempotency-Key")
            captured_calls.append(("GET", self.path, idem))
            if self.path.startswith("/v1/ndr"):
                awb = "DLVXPROC1" if "DLVXPROC1" in self.path else "DLVXPROC2"
                self._send_json(200, _ndr_json(awb, f"NDR_{awb}"))
                return
            if self.path.startswith("/v1/shipments/"):
                awb = self.path.split("/")[-1]
                self._send_json(200, shipments_state[awb])
                return
            self._send_json(404, {"error": {"code": "NOT_FOUND", "message": "Not found"}})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length)
            payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            idem = self.headers.get("Idempotency-Key")
            captured_calls.append(("POST", self.path, idem))

            if self.path == "/v1/shipments/DLVXPROC1/reattempt":
                shipments_state["DLVXPROC1"]["status"] = "REATTEMPT_SCHEDULED"
                shipments_state["DLVXPROC1"]["next_attempt"] = {
                    "date": payload["date"],
                    "slot": payload["slot"],
                }
                self._send_json(200, shipments_state["DLVXPROC1"])
                return

            if self.path == "/v1/shipments/DLVXPROC2/rto":
                # Simulate post-commit upstream 500: mutation landed, HTTP 500 returned!
                shipments_state["DLVXPROC2"]["status"] = "RTO_CONFIRMED"
                self._send_json(
                    500, {"error": {"code": "UPSTREAM_500", "message": "Post-commit error"}}
                )
                return

            self._send_json(404, {"error": {"code": "NOT_FOUND", "message": "Not found"}})

    mock_srv = ThreadingHTTPServer(("127.0.0.1", tms_port), _MockTmsHandler)
    srv_thread = threading.Thread(target=mock_srv.serve_forever, daemon=True)
    srv_thread.start()

    gw_secret = "xproc-gateway-shared-secret-1234"
    gw_env = os.environ.copy()
    gw_env.update(
        {
            "APP_ENV": "development",
            "HOST": "127.0.0.1",
            "PORT": str(gw_port),
            "GATEWAY_SHARED_SECRET": gw_secret,
            "LOG_HASH_SALT": "xproc-salt-12345678",
            "TMS_BASE_URL": f"http://127.0.0.1:{tms_port}",
            "STARTUP_QUARANTINE_SECONDS": "0",
            "TMS_RATE_LIMIT_PER_MINUTE": "30",
            "WRITE_RETRY_ON_429": "false",
            "SHUTDOWN_GRACE_SECONDS": "2",
        }
    )
    gw_proc = subprocess.Popen(
        [str(rust_bin)],
        env=gw_env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    try:
        gw_base = f"http://127.0.0.1:{gw_port}"
        deadline = time.monotonic() + 10.0
        ready = False
        while time.monotonic() < deadline:
            try:
                r = httpx.get(f"{gw_base}/readyz", timeout=1.0)
                if r.status_code == 200:
                    ready = True
                    break
            except Exception:
                pass
            time.sleep(0.1)
        assert ready, "Rust tms-gateway binary failed to become ready within 10s"

        db_url = f"sqlite+aiosqlite:///{tmp_path / 'xproc.db'}"
        engine, _ = create_engine_and_sessionmaker(db_url)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await engine.dispose()

        settings = Settings(
            app_env="test",
            eval_endpoints_enabled=True,
            ndr_poller_enabled=False,
            reminder_worker_enabled=False,
            database_url=db_url,
            llm_provider="fallback",
            tms_gateway_mode="rust",
            tms_gateway_url=gw_base,
            gateway_shared_secret=gw_secret,
        )
        app = create_app(custom_settings=settings)
        with TestClient(app) as client:
            assert client.get("/readyz").status_code == 200

            # 1. End-to-end eval conversation through Python -> Rust -> Mock TMS
            r0 = client.post(
                "/api/eval/conversations",
                json={"awb": "DLVXPROC1", "tms_api_key": "xproc-key-1"},
            )
            assert r0.status_code == 200
            cid = r0.json()["conversation_id"]
            assert client.post(
                f"/api/eval/conversations/{cid}/messages",
                json={"text": "Deliver tomorrow morning"},
            ).status_code == 200
            r2 = client.post(
                f"/api/eval/conversations/{cid}/messages",
                json={"text": "Yes confirm"},
            )
            assert r2.status_code == 200
            assert shipments_state["DLVXPROC1"]["status"] == "REATTEMPT_SCHEDULED"

            # 2. Ambiguous 500 on write: Rust MUST return 502 with 0 retries,
            # and Python OutboxService reconciles via GET /shipments/DLVXPROC2!
            async with RustGatewayTmsClient(
                "xproc-key-2", gateway_url=gw_base, shared_secret=gw_secret
            ) as rs_client:
                _, session_factory = create_engine_and_sessionmaker(db_url)
                async with session_factory() as s:
                    await _seed_shipment(s, "DLVXPROC2")
                    ob, shp = await OutboxService(s, rs_client).execute_write(
                        awb="DLVXPROC2",
                        ndr_id="NDR_DLVXPROC2",
                        conversation_id=None,
                        action_type="rto",
                        payload={"reason": "Customer refused"},
                    )
                    assert ob.status == OutboxStatus.SUCCEEDED.value
                    assert shp is not None and shp.status == "RTO_CONFIRMED"

                # Rust never retried the 500 POST!
                rto_posts = [c for c in captured_calls if c[1] == "/v1/shipments/DLVXPROC2/rto"]
                assert len(rto_posts) == 1
                assert rto_posts[0][2] == ob.idempotency_key
    finally:
        gw_proc.terminate()
        try:
            gw_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            gw_proc.kill()
        mock_srv.shutdown()
        mock_srv.server_close()


@respx.mock
async def test_backend_startup_and_poller_do_not_call_tms_before_gateway_ready(tmp_path) -> None:
    from fastapi.testclient import TestClient

    from app.db.base import Base
    from app.db.session import create_engine_and_sessionmaker
    from app.main import create_app

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'gate_ready.db'}"
    engine, session_factory = create_engine_and_sessionmaker(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()

    gw_url = "http://tms-gateway.notready:8080"
    respx.get(f"{gw_url}/readyz").mock(return_value=httpx.Response(503, json={"status": "draining"}))
    ndr_route = respx.get(
        f"{gw_url}/internal/v1/ndr",
        params={"status": "open", "page": "1", "per_page": "50"},
    ).mock(return_value=httpx.Response(200, json=_ndr_json("DLV_NEVER", "NDR_NEVER")))

    settings = Settings(
        app_env="test",
        ndr_poller_enabled=True,
        ndr_poll_interval_seconds=60,
        reminder_worker_enabled=False,
        database_url=db_url,
        tms_api_key="key-ready-check",
        tms_gateway_mode="rust",
        tms_gateway_url=gw_url,
        gateway_shared_secret="secret-ready-check-1234",
    )
    app = create_app(custom_settings=settings)
    with TestClient(app) as client:
        # Backend starts safely and /healthz is 200 even while gateway /readyz is 503
        assert client.get("/healthz").status_code == 200
        assert client.get("/readyz").status_code == 503
        # Poller deferred cycle without issuing TMS requests before readiness
        poller = app.state.ndr_poller
        stats = await poller.poll_once()
        assert stats.pages_fetched == 0
        assert ndr_route.call_count == 0

    # Once gateway /readyz becomes 200, polling proceeds normally
    respx.get(f"{gw_url}/readyz").mock(return_value=httpx.Response(200, json={"status": "ready"}))
    async with RustGatewayTmsClient("key-ready-check", gateway_url=gw_url, shared_secret="secret-ready-check-1234") as c:
        ready_poller = NdrPoller(
            session_factory,
            c,
            readiness_check=lambda: __import__("app.integrations.rust_gateway_client", fromlist=["check_gateway_ready"]).check_gateway_ready(gw_url),
        )
        stats2 = await ready_poller.poll_once()
        assert stats2.pages_fetched == 1
        assert ndr_route.call_count == 1


@respx.mock
async def test_deferred_startup_recovery_runs_with_poller_disabled(tmp_path) -> None:
    import time
    from fastapi.testclient import TestClient

    from app.db.base import Base
    from app.db.session import create_engine_and_sessionmaker
    from app.main import create_app

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'rec_nopoll.db'}"
    engine, session_factory = create_engine_and_sessionmaker(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with session_factory() as s:
        await _seed_shipment(s, "DLV_NOPOLL")
        s.add(
            TmsWriteOutbox(
                awb="DLV_NOPOLL",
                ndr_id="NDR_NOPOLL",
                action_type="reattempt",
                operation_identity="DLV_NOPOLL:NDR_NOPOLL:reattempt",
                idempotency_key="22222222-2222-5222-8222-222222222222",
                payload_json={"date": "2026-12-28", "slot": "morning", "note": "ok"},
                status=OutboxStatus.PENDING.value,
                attempts=0,
            )
        )
        await s.commit()
    await engine.dispose()

    gw_url = "http://tms-gateway.nopoll:8080"
    gw_is_ready = False

    def _readyz(_req: httpx.Request) -> httpx.Response:
        if gw_is_ready:
            return httpx.Response(200, json={"status": "ready"})
        return httpx.Response(503, json={"status": "draining"})

    respx.get(f"{gw_url}/readyz").mock(side_effect=_readyz)
    get_shp = respx.get(f"{gw_url}/internal/v1/shipments/DLV_NOPOLL").mock(
        return_value=httpx.Response(
            200,
            json=_shipment_json(
                "DLV_NOPOLL",
                "REATTEMPT_SCHEDULED",
                next_attempt={"date": "2026-12-28", "slot": "morning"},
            ),
        )
    )

    settings = Settings(
        app_env="test",
        ndr_poller_enabled=False,
        reminder_worker_enabled=False,
        database_url=db_url,
        tms_api_key="key-nopoll",
        tms_gateway_mode="rust",
        tms_gateway_url=gw_url,
        gateway_shared_secret="secret-nopoll-1234",
    )
    app = create_app(custom_settings=settings)
    with TestClient(app) as client:
        # Process liveness /healthz stays 200 OK while gateway /readyz is 503;
        # zero TMS requests are sent and deferred recovery waits.
        assert client.get("/healthz").status_code == 200
        assert client.get("/readyz").status_code == 503
        assert app.state.startup_recovery_done is False
        assert get_shp.call_count == 0

        # Gateway becomes ready; lifecycle recovery task executes automatically even with poller disabled
        gw_is_ready = True
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not app.state.startup_recovery_done:
            time.sleep(0.05)

        assert app.state.startup_recovery_done is True
        assert app.state.recovery_runs == 1
        assert get_shp.call_count == 1
        assert client.get("/readyz").status_code == 200

    # Verify DB record persisted as SUCCEEDED with original Idempotency-Key intact
    _, verify_factory = create_engine_and_sessionmaker(db_url)
    async with verify_factory() as vs:
        row = (
            await vs.execute(select(TmsWriteOutbox).where(TmsWriteOutbox.awb == "DLV_NOPOLL"))
        ).scalar_one()
        assert row.status == OutboxStatus.SUCCEEDED.value
        assert row.idempotency_key == "22222222-2222-5222-8222-222222222222"


@respx.mock
async def test_deferred_startup_recovery_single_execution_with_poller_enabled(tmp_path) -> None:
    import time
    from fastapi.testclient import TestClient

    from app.db.base import Base
    from app.db.session import create_engine_and_sessionmaker
    from app.main import create_app

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'rec_poll.db'}"
    engine, session_factory = create_engine_and_sessionmaker(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with session_factory() as s:
        await _seed_shipment(s, "DLV_POLLREC")
        s.add(
            TmsWriteOutbox(
                awb="DLV_POLLREC",
                ndr_id="NDR_POLLREC",
                action_type="rto",
                operation_identity="DLV_POLLREC:NDR_POLLREC:rto",
                idempotency_key="33333333-3333-5333-8333-333333333333",
                payload_json={"reason": "Customer refused"},
                status=OutboxStatus.PENDING.value,
                attempts=1,
            )
        )
        await s.commit()
    await engine.dispose()

    gw_url = "http://tms-gateway.withpoll:8080"
    gw_is_ready = False

    def _readyz(_req: httpx.Request) -> httpx.Response:
        if gw_is_ready:
            return httpx.Response(200, json={"status": "ready"})
        return httpx.Response(503, json={"status": "draining"})

    respx.get(f"{gw_url}/readyz").mock(side_effect=_readyz)
    get_shp = respx.get(f"{gw_url}/internal/v1/shipments/DLV_POLLREC").mock(
        return_value=httpx.Response(200, json=_shipment_json("DLV_POLLREC", "RTO_CONFIRMED"))
    )
    respx.get(
        f"{gw_url}/internal/v1/ndr",
        params={"status": "open", "page": "1", "per_page": "50"},
    ).mock(return_value=httpx.Response(200, json={"data": [], "page": 1, "per_page": 50, "total": 0, "next_page": None}))

    settings = Settings(
        app_env="test",
        ndr_poller_enabled=True,
        ndr_poll_interval_seconds=5,
        reminder_worker_enabled=False,
        database_url=db_url,
        tms_api_key="key-withpoll",
        tms_gateway_mode="rust",
        tms_gateway_url=gw_url,
        gateway_shared_secret="secret-withpoll-1234",
    )
    app = create_app(custom_settings=settings)
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        assert get_shp.call_count == 0
        assert app.state.startup_recovery_done is False

        gw_is_ready = True
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not app.state.startup_recovery_done:
            time.sleep(0.05)
        time.sleep(0.3)

        assert app.state.startup_recovery_done is True
        # Lock + startup_recovery_done guarantees recovery runs strictly once
        assert app.state.recovery_runs == 1
        assert get_shp.call_count == 1


