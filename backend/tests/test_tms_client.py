import httpx
import pytest
import respx

from app.integrations.tms_client import (
    PriorityRateLimiter,
    RequestPriority,
    TmsAmbiguousWriteError,
    TmsClient,
    TmsTransientError,
    TmsValidationError,
)


async def test_rate_limiter_enforces_limit_and_priority() -> None:
    now = [0.0]
    sleeps: list[float] = []

    def fake_clock() -> float:
        return now[0]

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    limiter = PriorityRateLimiter(
        rate_per_minute=5,
        window_seconds=60.0,
        reserved_for_high=2,
        clock=fake_clock,
        sleeper=fake_sleep,
    )
    # LOW priority allowed up to 5 - 2 = 3 calls before waiting
    await limiter.acquire(RequestPriority.LOW)
    await limiter.acquire(RequestPriority.LOW)
    await limiter.acquire(RequestPriority.LOW)
    assert sleeps == []

    # HIGH priority can still use the 2 reserved slots immediately
    await limiter.acquire(RequestPriority.HIGH)
    await limiter.acquire(RequestPriority.HIGH)
    assert sleeps == []

    # 6th call waits for window rollover
    await limiter.acquire(RequestPriority.HIGH)
    assert len(sleeps) == 1
    assert sleeps[0] >= 60.0


@respx.mock
async def test_tms_client_retries_429_and_500() -> None:
    sleeps: list[float] = []

    async def fake_sleep(s: float) -> None:
        sleeps.append(s)

    route = respx.get("https://tms.example/v1/pincodes/560038").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "1"}, json={"error": {"code": "RATE_LIMIT", "message": "slow"}}),
            httpx.Response(500, json={"error": {"code": "INTERNAL", "message": "flaky"}}),
            httpx.Response(200, json={"pincode": "560038", "valid": True, "serviceable": True}),
        ]
    )

    async with TmsClient(
        "test-key",
        base_url="https://tms.example",
        rate_limiter=PriorityRateLimiter(rate_per_minute=100),
        max_retries=4,
        sleeper=fake_sleep,
    ) as client:
        res = await client.check_pincode("560038")

    assert route.call_count == 3
    assert res.valid is True
    assert res.serviceable is True
    assert len(sleeps) == 2
    assert sleeps[0] >= 1.0


@respx.mock
async def test_tms_client_exhausted_500_raises_transient_error() -> None:
    async def fake_sleep(_: float) -> None:
        return None

    respx.get("https://tms.example/v1/shipments/DLV1").mock(
        return_value=httpx.Response(500, json={"error": {"code": "ERR", "message": "down"}})
    )

    async with TmsClient(
        "test-key",
        base_url="https://tms.example",
        rate_limiter=PriorityRateLimiter(rate_per_minute=100),
        max_retries=3,
        sleeper=fake_sleep,
    ) as client:
        with pytest.raises(TmsTransientError):
            await client.get_shipment("DLV1")


@respx.mock
async def test_tms_client_write_timeout_raises_ambiguous_without_blind_retry() -> None:
    route = respx.post("https://tms.example/v1/shipments/DLV1/reattempt").mock(
        side_effect=httpx.ReadTimeout("timed out")
    )

    async with TmsClient(
        "test-key",
        base_url="https://tms.example",
        rate_limiter=PriorityRateLimiter(rate_per_minute=100),
        max_retries=3,
    ) as client:
        with pytest.raises(TmsAmbiguousWriteError):
            await client.schedule_reattempt(
                "DLV1",
                date_iso="2026-12-28",
                slot="morning",
                note="test",
                idempotency_key="idem-1",
            )

    # Critical: write timeout must NOT blindly retry in transport loop
    assert route.call_count == 1


@respx.mock
async def test_tms_client_422_raises_validation_error() -> None:
    respx.post("https://tms.example/v1/shipments/DLV1/reattempt").mock(
        return_value=httpx.Response(
            422, json={"error": {"code": "SUNDAY", "message": "No deliveries on Sunday"}}
        )
    )

    async with TmsClient(
        "test-key",
        base_url="https://tms.example",
        rate_limiter=PriorityRateLimiter(rate_per_minute=100),
    ) as client:
        with pytest.raises(TmsValidationError) as exc_info:
            await client.schedule_reattempt(
                "DLV1",
                date_iso="2026-12-27",
                slot="morning",
                note="test",
                idempotency_key="idem-sun",
            )
    assert exc_info.value.error_code == "SUNDAY"
