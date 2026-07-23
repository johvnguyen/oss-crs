#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Hand-rolled token bucket, no external rate-limiting library.

Uses virtual scheduling (a la Guava's SmoothRateLimiter): every reserve()
call refills based on elapsed time, then unconditionally debits one token
(possibly driving the balance negative), and computes the wait from that
post-debit balance. Because the debit happens atomically under the lock,
concurrent callers queue up correctly instead of racing to read a still-high
token count before any of them writes back.
"""
import threading
import time


class TokenBucket:
    """Paces callers to `rate_per_sec` tokens/sec with burst capacity `capacity`."""

    def __init__(self, rate_per_sec: float, capacity: float, clock=time.monotonic):
        if rate_per_sec <= 0:
            raise ValueError("rate_per_sec must be positive")
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        self._rate = rate_per_sec
        self._capacity = capacity
        self._clock = clock
        self._tokens = capacity
        self._last_refill = clock()
        self._lock = threading.Lock()

    def reserve(self) -> float:
        """Reserve one token; return the delay (seconds) before it's usable.

        Pure computation, no sleeping -- takes a fake clock in tests, and is
        safe to call from either a threaded or an asyncio proxy implementation
        since the only shared state is behind `self._lock`.
        """
        with self._lock:
            now = self._clock()
            elapsed = now - self._last_refill
            if elapsed > 0:
                self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)
                self._last_refill = now
            self._tokens -= 1
            if self._tokens >= 0:
                return 0.0
            return -self._tokens / self._rate

    def acquire(self) -> float:
        """Reserve a token and actually sleep for the computed delay.

        Returns the delay applied, so callers can log it.
        """
        delay = self.reserve()
        if delay > 0:
            time.sleep(delay)
        return delay
