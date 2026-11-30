"""In-memory failure limiter for guessable inputs (passwords, pairing codes).

Counts FAILURES per key in a sliding window; a key with too many recent
failures is refused until the oldest one ages out. Memory is bounded: at most
``max_keys`` keys are tracked (the stalest are dropped first), and each key
keeps at most ``max_failures`` timestamps.

State is per process and resets on restart. That is acceptable for a
single-process, localhost-only server; a multi-process or remote deployment
needs a shared store (documented in the README's threat model).
"""

from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict, deque
from typing import Callable


class RateLimitedError(Exception):
    def __init__(self, retry_after_s: int) -> None:
        super().__init__(f"rate limited; retry after {retry_after_s} s")
        self.retry_after_s = retry_after_s


class FailureLimiter:
    def __init__(self, max_failures: int, window_s: float, *, max_keys: int = 10_000,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.max_failures = max_failures
        self.window_s = window_s
        self._max_keys = max_keys
        self._clock = clock
        self._failures: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    def check(self, *keys: str) -> None:
        """Raises RateLimitedError if any key has used up its failures."""
        now = self._clock()
        with self._lock:
            waits = [self._wait(key, now) for key in keys]
        wait = max(waits, default=0.0)
        if wait > 0:
            raise RateLimitedError(max(1, math.ceil(wait)))

    def failure(self, *keys: str) -> None:
        now = self._clock()
        with self._lock:
            for key in keys:
                entries = self._failures.pop(key, None) or deque(maxlen=self.max_failures)
                entries.append(now)
                self._failures[key] = entries       # most recently used last
                while len(self._failures) > self._max_keys:
                    self._failures.popitem(last=False)

    def reset(self, *keys: str) -> None:
        with self._lock:
            for key in keys:
                self._failures.pop(key, None)

    def _wait(self, key: str, now: float) -> float:
        entries = self._failures.get(key)
        if not entries:
            return 0.0
        while entries and now - entries[0] >= self.window_s:
            entries.popleft()
        if len(entries) < self.max_failures:
            return 0.0
        return self.window_s - (now - entries[0])
