import asyncio
import enum
import random
import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any, Protocol, runtime_checkable

import httpx

from app.core.config import get_settings
from app.core.logging import get_logger
from app.schemas.tms import (
    TmsNdrPage,
    TmsPincodeResult,
    TmsShipment,
    TmsTenantCreated,
)

logger = get_logger(__name__)


class RequestPriority(int, enum.Enum):
    HIGH = 0  # Customer actions, write-backs, live eval, pincode checks
    LOW = 1   # Background NDR polling


class TmsError(Exception):
    """Base structured error for Dellivery TMS API."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: str | None = None,
        retryable: bool = False,
        retry_after_seconds: int | None = None,
        pre_send: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.retryable = retryable
        self.retry_after_seconds = retry_after_seconds
        self.pre_send = pre_send


class TmsAuthError(TmsError):
    """Internal gateway or upstream TMS authentication/authorization rejection (401/403)."""


class TmsValidationError(TmsError):
    """Non-retryable 4xx domain/validation error from TMS (e.g., SUNDAY, BAD_PINCODE)."""


class TmsRateLimitError(TmsError):
    """429 rate-limit exhausted or cooldown active."""


class TmsTransientError(TmsError):
    """5xx or transient connectivity error on read operations."""


class TmsGatewayPreSendError(TmsTransientError):
    """Confirmed pre-transmission failure before upstream TMS mutation handler executed."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: str | None = None,
        retryable: bool = True,
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            error_code=error_code,
            retryable=retryable,
            retry_after_seconds=retry_after_seconds,
            pre_send=True,
        )


class TmsAmbiguousWriteError(TmsError):
    """Write request timed out or returned ambiguous 5xx after send; must reconcile via GET."""


@runtime_checkable
class TmsGatewayPort(Protocol):
    """Transport-agnostic outbound TMS client port implemented by Python TmsClient and RustGatewayTmsClient."""

    async def close(self) -> None: ...

    async def __aenter__(self) -> "TmsGatewayPort": ...

    async def __aexit__(self, *args: object) -> None: ...

    async def get_ndr_page(
        self,
        *,
        status: str = "open",
        page: int = 1,
        per_page: int = 50,
        priority: RequestPriority = RequestPriority.LOW,
    ) -> TmsNdrPage: ...

    async def get_ndr_by_awb(
        self,
        awb: str,
        *,
        priority: RequestPriority = RequestPriority.HIGH,
    ) -> TmsNdrPage: ...

    async def get_shipment(
        self,
        awb: str,
        *,
        priority: RequestPriority = RequestPriority.HIGH,
    ) -> TmsShipment: ...

    async def check_pincode(
        self,
        pincode: str,
        *,
        priority: RequestPriority = RequestPriority.HIGH,
    ) -> TmsPincodeResult: ...

    async def schedule_reattempt(
        self,
        awb: str,
        *,
        date_iso: str,
        slot: str,
        note: str,
        idempotency_key: str,
    ) -> TmsShipment: ...

    async def update_address(
        self,
        awb: str,
        *,
        line1: str,
        landmark: str,
        city: str,
        pincode: str,
        idempotency_key: str,
    ) -> TmsShipment: ...

    async def switch_to_prepaid(
        self,
        awb: str,
        *,
        idempotency_key: str,
    ) -> TmsShipment: ...

    async def confirm_rto(
        self,
        awb: str,
        *,
        reason: str,
        idempotency_key: str,
    ) -> TmsShipment: ...

    async def opt_out(
        self,
        awb: str,
        *,
        idempotency_key: str,
    ) -> TmsShipment: ...


class PriorityRateLimiter:
    """
    Shared sliding-window rate limiter targeting <= 25 req/min per tenant key,
    with priority reservation so live actions preempt background polling.
    """

    def __init__(
        self,
        rate_per_minute: int = 25,
        window_seconds: float = 60.0,
        reserved_for_high: int = 3,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.rate_per_minute = max(1, rate_per_minute)
        self.window_seconds = window_seconds
        self.reserved_for_high = min(reserved_for_high, max(0, self.rate_per_minute - 1))
        self._clock = clock
        self._sleep = sleeper
        self._timestamps: deque[float] = deque()
        self._paused_until: float = 0.0
        self._lock = asyncio.Lock()

    def notify_rate_limited(self, retry_after_seconds: float) -> None:
        now = self._clock()
        until = now + max(0.5, retry_after_seconds)
        if until > self._paused_until:
            self._paused_until = until

    async def acquire(self, priority: RequestPriority = RequestPriority.HIGH) -> None:
        while True:
            wait_for = 0.0
            async with self._lock:
                now = self._clock()
                if now < self._paused_until:
                    wait_for = self._paused_until - now
                else:
                    cutoff = now - self.window_seconds
                    while self._timestamps and self._timestamps[0] <= cutoff:
                        self._timestamps.popleft()

                    limit = (
                        self.rate_per_minute
                        if priority == RequestPriority.HIGH
                        else max(1, self.rate_per_minute - self.reserved_for_high)
                    )
                    if len(self._timestamps) < limit:
                        self._timestamps.append(now)
                        return

                    oldest = self._timestamps[0]
                    wait_for = max(0.05, (oldest + self.window_seconds) - now + 0.01)

            await self._sleep(wait_for)


class TmsClient:
    """Asynchronous, rate-limited, retry-resilient client for the Dellivery TMS API."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str | None = None,
        rate_limiter: PriorityRateLimiter | None = None,
        timeout_seconds: float | None = None,
        max_retries: int | None = None,
        http_client: httpx.AsyncClient | None = None,
        sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        settings = get_settings()
        self.base_url = (base_url or settings.tms_base_url).rstrip("/")
        self.api_key = api_key
        self.rate_limiter = rate_limiter or PriorityRateLimiter(
            rate_per_minute=settings.tms_rate_limit_per_minute
        )
        self.timeout_seconds = timeout_seconds or settings.tms_request_timeout_seconds
        self.max_retries = max_retries or settings.tms_max_retries
        self._sleep = sleeper
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(self.timeout_seconds),
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> "TmsClient":
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()

    @staticmethod
    async def create_sandbox_tenant(
        name: str,
        *,
        base_url: str | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> TmsTenantCreated:
        settings = get_settings()
        url_base = (base_url or settings.tms_base_url).rstrip("/")
        owns = http_client is None
        client = http_client or httpx.AsyncClient(base_url=url_base, timeout=15.0)
        try:
            resp = await client.post("/v1/sandbox/tenants", json={"name": name})
            resp.raise_for_status()
            data = resp.json()
            return TmsTenantCreated(
                tenant_id=data["tenant_id"],
                api_key=data["api_key"],
                ndr_events=int(data.get("ndr_events", 0)),
                extra={k: v for k, v in data.items() if k not in {"tenant_id", "api_key", "ndr_events"}},
            )
        finally:
            if owns:
                await client.aclose()

    @staticmethod
    def _parse_error_payload(response: httpx.Response) -> tuple[str | None, str]:
        try:
            body = response.json()
            if isinstance(body, dict) and isinstance(body.get("error"), dict):
                err = body["error"]
                return err.get("code"), str(err.get("message", response.text))
            return None, str(body)
        except Exception:
            return None, response.text[:300]

    @staticmethod
    def _parse_retry_after(response: httpx.Response) -> float:
        raw = response.headers.get("Retry-After")
        if raw:
            try:
                return max(0.5, float(raw))
            except ValueError:
                pass
        return 2.0

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        priority: RequestPriority = RequestPriority.HIGH,
        is_write: bool = False,
    ) -> dict[str, Any]:
        headers: dict[str, str] = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key

        last_err: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            await self.rate_limiter.acquire(priority=priority)
            try:
                response = await self._client.request(
                    method,
                    path,
                    params=params,
                    json=json_body,
                    headers=headers,
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_err = exc
                logger.warning(
                    "TMS request transport/timeout failure",
                    extra={
                        "extra_fields": {
                            "method": method,
                            "path": path,
                            "attempt": attempt,
                            "is_write": is_write,
                            "error_type": type(exc).__name__,
                        }
                    },
                )
                # CRITICAL: On write timeout/transport failure, never blindly retry with a new key;
                # raise ambiguous error so OutboxService reconciles via GET before deciding.
                if is_write:
                    raise TmsAmbiguousWriteError(
                        f"Ambiguous write failure on {method} {path}: {type(exc).__name__}",
                        retryable=False,
                    ) from exc
                if attempt < self.max_retries:
                    delay = min(16.0, (0.5 * (2 ** (attempt - 1))) + random.uniform(0, 0.35))
                    await self._sleep(delay)
                    continue
                raise TmsTransientError(
                    f"TMS read failed after {self.max_retries} attempts: {type(exc).__name__}",
                    retryable=True,
                ) from exc

            if response.status_code == 429:
                retry_after = self._parse_retry_after(response)
                self.rate_limiter.notify_rate_limited(retry_after)
                logger.warning(
                    "TMS rate limited (429)",
                    extra={"extra_fields": {"path": path, "retry_after": retry_after, "attempt": attempt}},
                )
                if attempt < self.max_retries:
                    await self._sleep(retry_after + random.uniform(0.05, 0.25))
                    continue
                raise TmsRateLimitError(
                    f"TMS rate limit exhausted on {method} {path}",
                    status_code=429,
                    error_code="RATE_LIMITED",
                    retryable=True,
                )

            if response.status_code >= 500:
                code, msg = self._parse_error_payload(response)
                logger.warning(
                    "TMS 5xx server error",
                    extra={
                        "extra_fields": {
                            "method": method,
                            "path": path,
                            "status_code": response.status_code,
                            "attempt": attempt,
                            "is_write": is_write,
                        }
                    },
                )
                if attempt < self.max_retries:
                    delay = min(16.0, (0.5 * (2 ** (attempt - 1))) + random.uniform(0, 0.35))
                    await self._sleep(delay)
                    continue
                if is_write:
                    raise TmsAmbiguousWriteError(
                        f"TMS write returned {response.status_code} after {attempt} attempts: {msg}",
                        status_code=response.status_code,
                        error_code=code,
                    )
                raise TmsTransientError(
                    f"TMS returned {response.status_code}: {msg}",
                    status_code=response.status_code,
                    error_code=code,
                    retryable=True,
                )

            if response.status_code in {401, 403}:
                code, msg = self._parse_error_payload(response)
                raise TmsAuthError(
                    f"TMS authentication error ({response.status_code} {code}): {msg}",
                    status_code=response.status_code,
                    error_code=code or "UPSTREAM_AUTH_ERROR",
                    retryable=False,
                )

            if response.status_code >= 400:
                code, msg = self._parse_error_payload(response)
                raise TmsValidationError(
                    f"TMS validation error ({response.status_code} {code}): {msg}",
                    status_code=response.status_code,
                    error_code=code,
                    retryable=False,
                )

            return response.json()

        raise TmsTransientError(f"TMS request exhausted retries: {last_err}")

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
            "/v1/ndr",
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
            "/v1/ndr",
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
            f"/v1/shipments/{awb}",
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
                f"/v1/pincodes/{pincode}",
                priority=priority,
            )
            return TmsPincodeResult.model_validate(data)
        except TmsValidationError as exc:
            if exc.status_code in {400, 404}:
                return TmsPincodeResult(pincode=pincode, valid=False, serviceable=False)
            raise

    async def schedule_reattempt(
        self,
        awb: str,
        *,
        date_iso: str,
        slot: str,
        note: str,
        idempotency_key: str,
    ) -> TmsShipment:
        data = await self._request(
            "POST",
            f"/v1/shipments/{awb}/reattempt",
            json_body={"date": date_iso, "slot": slot, "note": note},
            idempotency_key=idempotency_key,
            priority=RequestPriority.HIGH,
            is_write=True,
        )
        return TmsShipment.model_validate(data)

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
        data = await self._request(
            "POST",
            f"/v1/shipments/{awb}/address",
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
        return TmsShipment.model_validate(data)

    async def switch_to_prepaid(
        self,
        awb: str,
        *,
        idempotency_key: str,
    ) -> TmsShipment:
        data = await self._request(
            "POST",
            f"/v1/shipments/{awb}/payment-mode",
            json_body={"mode": "prepaid"},
            idempotency_key=idempotency_key,
            priority=RequestPriority.HIGH,
            is_write=True,
        )
        return TmsShipment.model_validate(data)

    async def confirm_rto(
        self,
        awb: str,
        *,
        reason: str,
        idempotency_key: str,
    ) -> TmsShipment:
        data = await self._request(
            "POST",
            f"/v1/shipments/{awb}/rto",
            json_body={"reason": reason},
            idempotency_key=idempotency_key,
            priority=RequestPriority.HIGH,
            is_write=True,
        )
        return TmsShipment.model_validate(data)

    async def opt_out(
        self,
        awb: str,
        *,
        idempotency_key: str,
    ) -> TmsShipment:
        data = await self._request(
            "POST",
            f"/v1/shipments/{awb}/opt-out",
            json_body={},
            idempotency_key=idempotency_key,
            priority=RequestPriority.HIGH,
            is_write=True,
        )
        return TmsShipment.model_validate(data)
