"""Attempt limiters for guessable inputs (passwords, pairing codes).

Each guess first RESERVES a slot under every key it counts against (for
example its client and "global") and is refused if any key already has
``max_attempts`` reservations in the sliding window. A successful guess
releases its reservations; a failed one leaves them, so they count until
they age out. Reserving before the (slow) check makes the limit exact under
concurrency: a burst of parallel guesses cannot all pass a check that runs
before any failure is recorded.

``PersistentLimiter`` keeps reservations in PostgreSQL (``rate_limit_attempts``),
so limits survive restarts and are shared by every server process; an
advisory transaction lock per key makes check-and-reserve atomic. Old rows
are pruned as new ones are written, so the table stays small (attempts are
themselves capped by the limits).

``MemoryLimiter`` has the same behaviour in one process's memory; tests use it.
"""

from __future__ import annotations

import itertools
import math
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable, Protocol

from sqlalchemy import delete, func, select, text

from .database import Database
from .db_models import RateLimitAttempt

PRUNE_AFTER = timedelta(days=1)


class RateLimitedError(Exception):
    def __init__(self, retry_after_s: int) -> None:
        super().__init__(f"rate limited; retry after {retry_after_s} s")
        self.retry_after_s = retry_after_s


@dataclass(frozen=True)
class Rule:
    key: str
    max_attempts: int
    window_s: float


@dataclass
class Reservation:
    """Slots held by one attempt; ``release`` gives them back (on success)."""

    release: Callable[[], None] = field(default=lambda: None)


class Limiter(Protocol):
    def reserve(self, scope: str, rules: list[Rule]) -> Reservation: ...

    def forget(self, scope: str, key: str) -> None: ...


class MemoryLimiter:
    """Per-process limiter. Memory is bounded: at most ``max_keys`` keys."""

    def __init__(self, *, max_keys: int = 10_000, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._max_keys = max_keys
        self._slots: OrderedDict[tuple[str, str], list[tuple[float, int]]] = OrderedDict()
        self._ids = itertools.count()
        self._lock = threading.Lock()

    def reserve(self, scope: str, rules: list[Rule]) -> Reservation:
        now = self._clock()
        with self._lock:
            wait = 0.0
            for rule in rules:
                slots = self._live(scope, rule, now)
                if len(slots) >= rule.max_attempts:
                    oldest_that_counts = slots[len(slots) - rule.max_attempts][0]
                    wait = max(wait, rule.window_s - (now - oldest_that_counts))
            if wait > 0:
                raise RateLimitedError(max(1, math.ceil(wait)))
            taken = []
            for rule in rules:
                slot = (now, next(self._ids))
                entries = self._slots.pop((scope, rule.key), [])
                entries.append(slot)
                self._slots[(scope, rule.key)] = entries           # most recently used last
                taken.append(((scope, rule.key), slot))
            while len(self._slots) > self._max_keys:
                self._slots.popitem(last=False)

        def release() -> None:
            with self._lock:
                for key, slot in taken:
                    if slot in self._slots.get(key, []):
                        self._slots[key].remove(slot)
        return Reservation(release)

    def forget(self, scope: str, key: str) -> None:
        with self._lock:
            self._slots.pop((scope, key), None)

    def _live(self, scope: str, rule: Rule, now: float) -> list[tuple[float, int]]:
        entries = self._slots.get((scope, rule.key), [])
        entries[:] = [slot for slot in entries if now - slot[0] < rule.window_s]
        return entries


class PersistentLimiter:
    """Limiter backed by PostgreSQL: survives restarts, shared by processes."""

    def __init__(self, database: Database, *, clock: Callable[[], datetime]) -> None:
        self._database = database
        self._clock = clock

    def reserve(self, scope: str, rules: list[Rule]) -> Reservation:
        now = self._clock()
        with self._database.session() as session:
            # One lock per (scope, key), taken in a fixed order: concurrent
            # attempts on the same key queue here instead of racing.
            for rule in sorted(rules, key=lambda r: r.key):
                session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
                                {"k": f"aether-rate:{scope}:{rule.key}"})
            wait = 0.0
            for rule in rules:
                since = now - timedelta(seconds=rule.window_s)
                recent = list(session.scalars(
                    select(RateLimitAttempt.attempted_at).where(
                        RateLimitAttempt.scope == scope, RateLimitAttempt.key == rule.key,
                        RateLimitAttempt.attempted_at > since)
                    .order_by(RateLimitAttempt.attempted_at.desc()).limit(rule.max_attempts)))
                if len(recent) >= rule.max_attempts:
                    wait = max(wait, rule.window_s - (now - recent[-1]).total_seconds())
            if wait > 0:
                raise RateLimitedError(max(1, math.ceil(wait)))
            rows = [RateLimitAttempt(scope=scope, key=rule.key, attempted_at=now) for rule in rules]
            session.add_all(rows)
            session.execute(delete(RateLimitAttempt).where(RateLimitAttempt.attempted_at < now - PRUNE_AFTER))
            session.flush()
            ids = [row.id for row in rows]

        def release() -> None:
            with self._database.session() as session:
                session.execute(delete(RateLimitAttempt).where(RateLimitAttempt.id.in_(ids)))
        return Reservation(release)

    def forget(self, scope: str, key: str) -> None:
        with self._database.session() as session:
            session.execute(delete(RateLimitAttempt).where(
                RateLimitAttempt.scope == scope, RateLimitAttempt.key == key))

    def count(self, scope: str) -> int:
        with self._database.session() as session:
            return session.scalar(select(func.count()).select_from(RateLimitAttempt).where(
                RateLimitAttempt.scope == scope)) or 0
