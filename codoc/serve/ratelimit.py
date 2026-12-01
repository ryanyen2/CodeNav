"""Per-login request rate limiting for the hub: each write wakes the daemon and fans out
to every browser, so an unbounded rate is a daemon DoS and a broadcast amplifier."""
from __future__ import annotations

import time
from dataclasses import dataclass


@dataclass
class _Bucket:
    tokens: float
    last: float


class RateLimiter:
    """A per-key token bucket: a minute's editing in a burst, then five writes a second,
    far above what a person types and far below what a loop can wake a daemon with."""
    CAPACITY = 60.0
    REFILL_PER_SEC = 5.0

    def __init__(self) -> None:
        self._buckets: dict[str, _Bucket] = {}

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = _Bucket(tokens=self.CAPACITY, last=now)
            self._buckets[key] = bucket
        elapsed = max(0.0, now - bucket.last)
        bucket.tokens = min(self.CAPACITY, bucket.tokens + elapsed * self.REFILL_PER_SEC)
        bucket.last = now
        if bucket.tokens >= 1.0:
            bucket.tokens -= 1.0
            return True
        return False
