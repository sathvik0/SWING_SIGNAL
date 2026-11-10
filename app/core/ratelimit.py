"""In-process sliding-window rate limiter.

Sufficient for a single API instance. Multi-instance deployments must swap the
backend for Redis/ElastiCache (see docs/ROADMAP.md); the interface stays the same.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request, status


class SlidingWindowLimiter:
    MAX_WINDOW = 3600.0

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()
        self._calls = 0

    def check(self, key: str, limit: int, window_seconds: float = 60.0) -> bool:
        now = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and q[0] <= now - window_seconds:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            self._calls += 1
            if self._calls % 2000 == 0:
                self._evict(now)
            return True

    def _evict(self, now: float) -> None:
        """Drop keys with no recent hits so per-IP/per-call keys cannot grow without bound."""
        for key in [k for k, q in self._hits.items() if not q or q[-1] <= now - self.MAX_WINDOW]:
            del self._hits[key]

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()
            self._calls = 0


limiter = SlidingWindowLimiter()


def enforce(request: Request, bucket: str, limit: int) -> None:
    client = request.client.host if request.client else "unknown"
    if not limiter.check(f"{bucket}:{client}", limit):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Rate limit exceeded")
