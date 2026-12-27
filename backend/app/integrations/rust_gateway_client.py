import uuid
from typing import Any

import httpx
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.integrations.tms_client import (
    PriorityRateLimiter,
    RequestPriority,
    TmsAmbiguousWriteError,
    TmsAuthError,
    TmsClient,
    TmsError,
    TmsGatewayPort,
    TmsGatewayPreSendError,
    TmsRateLimitError,
    TmsTransientError,
    TmsValidationError,
)
from app.schemas.tms import TmsNdrPage, TmsPincodeResult, TmsShipment

logger = get_logger(__name__)


class RustGatewayTmsClient:
    """
    Async TMS client adapter targeting the standalone Rust tms-gateway service.

    Responsibilities preserved strictly in Python:
    - Idempotency-Key values supplied by OutboxService are forwarded verbatim.
    - Never blindly retries writes locally; distinguishes pre-send failures from
      post-send ambiguous writes so OutboxService reconciles safely via GET.
    """

    def __init__(
        self,
        api_key: str,
        *,
        gateway_url: str | None = None,
        shared_secret: str | None = None,
        connect_timeout_seconds: float | None = None,
        read_timeout_seconds: float | None = None,
        write_timeout_seconds: float | None = None,
        http_client: httpx.AsyncClient | None = None,
        settings: Settings | None = None,
    ) -> None:
        cfg = settings or get_settings()
        self.api_key = api_key
        self.gateway_url = (gateway_url or cfg.tms_gateway_url).rstrip("/")
        self.shared_secret = shared_secret if shared_secret is not None else cfg.gateway_shared_secret
        self.connect_timeout_seconds = (
            connect_timeout_seconds
            if connect_timeout_seconds is not None
            else cfg.tms_gateway_connect_timeout_seconds
        )
        self.read_timeout_seconds = (
            read_timeout_seconds
            if read_timeout_seconds is not None
            else cfg.tms_gateway_read_timeout_seconds
        )
        self.write_timeout_seconds = (
            write_timeout_seconds
            if write_timeout_seconds is not None
            else cfg.tms_gateway_write_timeout_seconds
        )
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            base_url=self.gateway_url,
            timeout=httpx.Timeout(
                timeout=max(self.read_timeout_seconds, self.write_timeout_seconds),
                connect=self.connect_timeout_seconds,
            ),
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> "RustGatewayTmsClient":
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()

    @staticmethod
    def _parse_retry_after(
        response: httpx.Response, error_detail: dict[str, Any]
    ) -> int | None:
        raw_json = error_detail.get("retry_after_seconds")
        if isinstance(raw_json, (int, float)) and raw_json > 0:
            return int(raw_json)
        header_val = response.headers.get("Retry-After")
        if header_val:
            try:
                parsed = float(header_val.strip())
                if parsed > 0:
                    return max(1, int(parsed))
            except ValueError:
                pass
        return None

    def _map_error_response(
        self,
        response: httpx.Response,
        *,
        route_label: str,
        is_write: bool,
    ) -> TmsError:
        detail: dict[str, Any] = {}
        try:
            payload = response.json()
            if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
                detail = payload["error"]
        except Exception:
            detail = {}

        category = str(detail.get("category") or "")
        code = detail.get("code")
        msg = str(detail.get("message") or f"Gateway returned HTTP {response.status_code}")
        upstream_status = detail.get("upstream_status")
        effective_status = (
            int(upstream_status)
            if isinstance(upstream_status, int)
            else response.status_code
        )
        retry_after = self._parse_retry_after(response, detail)
        pre_send = bool(detail.get("pre_send", False))

        if category in {"GATEWAY_AUTH", "UPSTREAM_AUTH"}:
            return TmsAuthError(
                msg,
                status_code=effective_status,
                error_code=code or category,
                retryable=False,
                pre_send=(category == "GATEWAY_AUTH"),
            )

        if category == "VALIDATION":
            return TmsValidationError(
                msg,
                status_code=effective_status,
                error_code=code,
                retryable=False,
                pre_send=pre_send,
            )

        if category == "RATE_LIMITED" or response.status_code == 429:
            return TmsRateLimitError(
                msg,
                status_code=429,
                error_code=code or "RATE_LIMITED",
                retryable=True,
                retry_after_seconds=retry_after,
                pre_send=True,
            )

        if category in {"STARTUP_QUARANTINE", "GATEWAY_DRAINING", "UPSTREAM_CONNECT_FAILED"}:
            return TmsGatewayPreSendError(
                msg,
                status_code=response.status_code,
                error_code=code or category,
                retryable=True,
                retry_after_seconds=retry_after,
            )

        if category == "AMBIGUOUS_WRITE" or (is_write and response.status_code >= 500):
            return TmsAmbiguousWriteError(
                msg,
                status_code=response.status_code,
                error_code=code or "AMBIGUOUS_WRITE",
                retryable=False,
                pre_send=False,
            )

        if category == "TRANSIENT_READ" or response.status_code >= 500:
            return TmsTransientError(
                msg,
                status_code=response.status_code,
                error_code=code or "TRANSIENT_READ",
                retryable=True,
                pre_send=pre_send,
            )

        if response.status_code in {401, 403}:
            return TmsAuthError(
                msg,
                status_code=response.status_code,
                error_code=code or "AUTH_ERROR",
                retryable=False,
                pre_send=pre_send,
            )

        if 400 <= response.status_code < 500:
            return TmsValidationError(
                msg,
                status_code=response.status_code,
                error_code=code,
                retryable=False,
                pre_send=pre_send,
            )

        logger.warning(
            "Unexpected Rust gateway error envelope",
            extra={
                "extra_fields": {
                    "route": route_label,
                    "status_code": response.status_code,
                    "is_write": is_write,
                }
            },
        )
        return TmsTransientError(msg, status_code=response.status_code, retryable=True)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        route_label: str,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        priority: RequestPriority = RequestPriority.HIGH,
        is_write: bool = False,
    ) -> dict[str, Any]:
        if is_write and (not idempotency_key or not idempotency_key.strip()):
            raise TmsValidationError(
                "Idempotency-Key is required for gateway write requests",
                status_code=400,
                error_code="MISSING_IDEMPOTENCY_KEY",
                retryable=False,
                pre_send=True,
            )

        timeout_secs = self.write_timeout_seconds if is_write else self.read_timeout_seconds
        # Signal Rust a slightly tighter deadline so Rust aborts cleanly before httpx drops the socket.
        rust_deadline_ms = max(200, int(timeout_secs * 800))

        headers: dict[str, str] = {
            "X-Gateway-Token": self.shared_secret,
            "X-TMS-API-Key": self.api_key,
            "X-Request-Priority": "low" if priority == RequestPriority.LOW else "high",
            "X-Request-Deadline-Ms": str(rust_deadline_ms),
            "X-Correlation-ID": str(uuid.uuid4()),
            "Content-Type": "application/json",
        }
        if idempotency_key is not None:
            # Forward exact Idempotency-Key verbatim without regenerating or mutating.
            headers["Idempotency-Key"] = idempotency_key

        req_timeout = httpx.Timeout(timeout=timeout_secs, connect=self.connect_timeout_seconds)

        try:
            response = await self._client.request(
                method,
                path,
                params=params,
                json=json_body,
                headers=headers,
                timeout=req_timeout,
            )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            logger.warning(
                "Pre-send connection failure reaching Rust TMS gateway",
                extra={
                    "extra_fields": {
                        "route": route_label,
                        "method": method,
                        "is_write": is_write,
                        "error_type": type(exc).__name__,
                    }
                },
            )
            if is_write:
                raise TmsGatewayPreSendError(
                    f"Pre-send connection failure to TMS gateway on {route_label}: {type(exc).__name__}",
                    error_code="GATEWAY_UNREACHABLE",
                    retryable=True,
                ) from exc
            raise TmsGatewayPreSendError(
                f"TMS gateway unreachable on {route_label}: {type(exc).__name__}",
                error_code="GATEWAY_UNREACHABLE",
                retryable=True,
            ) from exc
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            logger.warning(
                "Post-transmission failure communicating with Rust TMS gateway",
                extra={
                    "extra_fields": {
                        "route": route_label,
                        "method": method,
                        "is_write": is_write,
                        "error_type": type(exc).__name__,
                    }
                },
            )
            if is_write:
                raise TmsAmbiguousWriteError(
                    f"Ambiguous post-send gateway failure on {route_label}: {type(exc).__name__}",
                    error_code="GATEWAY_POST_SEND_TIMEOUT",
                    retryable=False,
                    pre_send=False,
                ) from exc
            raise TmsTransientError(
                f"TMS gateway read failed on {route_label}: {type(exc).__name__}",
                retryable=True,
                pre_send=False,
            ) from exc

        if response.status_code >= 400:
            raise self._map_error_response(
                response, route_label=route_label, is_write=is_write
            )

        try:
            data = response.json()
            if not isinstance(data, dict):
                raise ValueError("Expected JSON object response from Rust TMS gateway")
            return data
        except Exception as exc:
            if is_write:
                raise TmsAmbiguousWriteError(
                    f"Unreadable JSON body after 2xx write from gateway on {route_label}",
                    status_code=response.status_code,
                    error_code="WRITE_INVALID_UPSTREAM_BODY",
                    retryable=False,
                    pre_send=False,
                ) from exc
            raise TmsTransientError(
                f"Invalid JSON payload from gateway on {route_label}",
                status_code=response.status_code,
                retryable=True,
            ) from exc

    async def get_ndr_page(
        self,
        *,
        status: str = "open",
        page: int = 1,
        per_page: int = 50,
        priority: RequestPriority = RequestPriority.LOW,
    ) -> TmsNdrPage:
        data = await self._request(
            "GET",
            "/internal/v1/ndr",
            route_label="/internal/v1/ndr",
            params={"status": status, "page": page, "per_page": per_page},
            priority=priority,
        )
        return TmsNdrPage.model_validate(data)

    async def get_ndr_by_awb(
        self,
        awb: str,
        *,
        priority: RequestPriority = RequestPriority.HIGH,
    ) -> TmsNdrPage:
        data = await self._request(
            "GET",
            "/internal/v1/ndr",
            route_label="/internal/v1/ndr",
            params={"awb": awb},
            priority=priority,
        )
        return TmsNdrPage.model_validate(data)

    async def get_shipment(
        self,
        awb: str,
        *,
        priority: RequestPriority = RequestPriority.HIGH,
    ) -> TmsShipment:
        data = await self._request(
            "GET",
            f"/internal/v1/shipments/{awb}",
            route_label="/internal/v1/shipments/:awb",
            priority=priority,
        )
        return TmsShipment.model_validate(data)

    async def check_pincode(
        self,
        pincode: str,
        *,
        priority: RequestPriority = RequestPriority.HIGH,
    ) -> TmsPincodeResult:
        try:
            data = await self._request(
                "GET",
                f"/internal/v1/pincodes/{pincode}",
                route_label="/internal/v1/pincodes/:pincode",
                priority=priority,
            )
            return TmsPincodeResult.model_validate(data)
        except TmsValidationError as exc:
            if exc.status_code in {400, 404}:
                return TmsPincodeResult(pincode=pincode, valid=False, serviceable=False)
            raise

    @staticmethod
    def _parse_write_shipment(data: dict[str, Any], route_label: str) -> TmsShipment:
        try:
            return TmsShipment.model_validate(data)
        except ValidationError as exc:
            raise TmsAmbiguousWriteError(
                f"Malformed TmsShipment schema after 2xx write from gateway on {route_label}",
                error_code="WRITE_INVALID_UPSTREAM_BODY",
                retryable=False,
                pre_send=False,
            ) from exc

    async def schedule_reattempt(
        self,
        awb: str,
        *,
        date_iso: str,
        slot: str,
        note: str,
        idempotency_key: str,
    ) -> TmsShipment:
        route_label = "/internal/v1/shipments/:awb/reattempt"
        data = await self._request(
            "POST",
            f"/internal/v1/shipments/{awb}/reattempt",
            route_label=route_label,
            json_body={"date": date_iso, "slot": slot, "note": note},
            idempotency_key=idempotency_key,
            priority=RequestPriority.HIGH,
            is_write=True,
        )
        return self._parse_write_shipment(data, route_label)

    async def update_address(
        self,
        awb: str,
        *,
        line1: str,
        landmark: str,
        city: str,
        pincode: str,
        idempotency_key: str,
    ) -> TmsShipment:
        route_label = "/internal/v1/shipments/:awb/address"
        data = await self._request(
            "POST",
            f"/internal/v1/shipments/{awb}/address",
            route_label=route_label,
            json_body={
                "line1": line1,
                "landmark": landmark,
                "city": city,
                "pincode": pincode,
            },
            idempotency_key=idempotency_key,
            priority=RequestPriority.HIGH,
            is_write=True,
        )
        return self._parse_write_shipment(data, route_label)

    async def switch_to_prepaid(
        self,
        awb: str,
        *,
        idempotency_key: str,
    ) -> TmsShipment:
        route_label = "/internal/v1/shipments/:awb/payment-mode"
        data = await self._request(
            "POST",
            f"/internal/v1/shipments/{awb}/payment-mode",
            route_label=route_label,
            json_body={"mode": "prepaid"},
            idempotency_key=idempotency_key,
            priority=RequestPriority.HIGH,
            is_write=True,
        )
        return self._parse_write_shipment(data, route_label)

    async def confirm_rto(
        self,
        awb: str,
        *,
        reason: str,
        idempotency_key: str,
    ) -> TmsShipment:
        route_label = "/internal/v1/shipments/:awb/rto"
        data = await self._request(
            "POST",
            f"/internal/v1/shipments/{awb}/rto",
            route_label=route_label,
            json_body={"reason": reason},
            idempotency_key=idempotency_key,
            priority=RequestPriority.HIGH,
            is_write=True,
        )
        return self._parse_write_shipment(data, route_label)

    async def opt_out(
        self,
        awb: str,
        *,
        idempotency_key: str,
    ) -> TmsShipment:
        route_label = "/internal/v1/shipments/:awb/opt-out"
        data = await self._request(
            "POST",
            f"/internal/v1/shipments/{awb}/opt-out",
            route_label=route_label,
            json_body={},
            idempotency_key=idempotency_key,
            priority=RequestPriority.HIGH,
            is_write=True,
        )
        return self._parse_write_shipment(data, route_label)


async def check_gateway_ready(
    gateway_url: str, *, timeout_seconds: float = 1.5
) -> bool:
    """Return True iff the standalone Rust gateway responds 200 OK on /readyz."""
    url = gateway_url.rstrip("/")
    try:
        async with httpx.AsyncClient(base_url=url, timeout=timeout_seconds) as client:
            resp = await client.get("/readyz")
            return resp.status_code == 200
    except Exception:
        return False


def build_tms_client(
    api_key: str,
    *,
    rate_limiter: PriorityRateLimiter | None = None,
    settings: Settings | None = None,
) -> TmsGatewayPort:
    """
    Construct either the standalone Rust gateway client or the legacy Python HTTPX client
    based on `TMS_GATEWAY_MODE` (`python` | `rust`).
    """
    cfg = settings or get_settings()
    if cfg.tms_gateway_mode == "rust":
        return RustGatewayTmsClient(api_key, settings=cfg)
    return TmsClient(
        api_key,
        base_url=cfg.tms_base_url,
        rate_limiter=rate_limiter,
        timeout_seconds=cfg.tms_request_timeout_seconds,
        max_retries=cfg.tms_max_retries,
    )
