import asyncio
import time
from collections import defaultdict, deque


class SlidingWindowRateLimiter:
    """In-memory per-key sliding-window rate limiter for public HTTP endpoints."""

    def __init__(self, *, limit_per_minute: int = 60, window_seconds: float = 60.0) -> None:
        self.limit_per_minute = max(1, limit_per_minute)
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = asyncio.Lock()

    async def allow(self, key: str) -> tuple[bool, int]:
        """Return ``(allowed, retry_after_seconds)`` for the given caller key."""
        now = time.monotonic()
        cutoff = now - self.window_seconds
        async with self._lock:
            q = self._hits[key]
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= self.limit_per_minute:
                retry_after = max(1, int(self.window_seconds - (now - q[0])) + 1)
                return False, retry_after
            q.append(now)
            return True, 0
