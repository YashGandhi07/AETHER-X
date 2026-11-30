"""Server-Sent Events fan-out for live telemetry.

One sampler task serves every subscriber: it takes a reading every
``interval_s`` through ``TelemetryService.sample()`` (so it shares the
one-sample-at-a-time lock with ``/current`` and recordings) and copies the
result into each subscriber's queue. Subscribers never trigger samples of
their own, so N clients cost the same hardware work as one.

Resource bounds:

* The sampler runs only while someone is subscribed; the last subscriber
  leaving cancels it.
* Samples run on one dedicated worker thread, off the event loop. A sample
  that has not finished after ``sample_timeout_s`` is reported as an error
  event, and no new sample starts until it returns, so a hung sensor can
  never pile up threads.
* At most ``max_subscribers`` streams; each has a queue of ``QUEUE_SIZE``
  events. A subscriber that falls behind loses its oldest events, it never
  grows memory or slows the others.
* Each stream ends after ``max_duration_s``; browsers reconnect on their own.

Streams never write to the database.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from aether_telemetry import TelemetrySnapshot

from .models import LiveTelemetryResponse, TelemetryResponse, TelemetryStreamStatus
from .telemetry import (
    TelemetryService,
    TelemetryStoppedError,
    TelemetryUnavailableError,
    format_utc,
    freshness,
    to_response,
)

logger = logging.getLogger("aether.api.telemetry_stream")

QUEUE_SIZE = 4                # events buffered per subscriber
HEARTBEAT_S = 15.0            # comment line sent when nothing else was sent for this long
SAMPLE_TIMEOUT_S = 10.0       # a reading normally takes 0.5 s (0.75 s more with its one retry)
MAX_STREAM_DURATION_S = 3600.0
RETRY_MS = 5000               # reconnection delay suggested to clients


class TelemetryStreamLimitError(Exception):
    """All stream slots are taken."""


class TelemetryStreamClosedError(Exception):
    """Streaming is not accepting subscribers (shutdown)."""


@dataclass(frozen=True)
class _Reading:
    seq: int
    snapshot: TelemetrySnapshot
    reading: TelemetryResponse      # validated once, shared by every subscriber


@dataclass(frozen=True)
class _Failure:
    seq: int
    code: str
    message: str
    at: datetime


@dataclass(frozen=True)
class _End:
    reason: str                     # "shutdown", "emergency_stop", "max_duration", "subscriber_limit"


_Event = _Reading | _Failure | _End


class _Subscriber:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[_Event] = asyncio.Queue(maxsize=QUEUE_SIZE)
        self.dropped = 0

    def offer(self, event: _Event) -> None:
        """Queues ``event``, discarding the oldest one if the queue is full."""
        if self.queue.full():
            self.queue.get_nowait()
            self.dropped += 1
        self.queue.put_nowait(event)

    def end(self, reason: str) -> None:
        """Replaces anything still queued with an end marker, so it is seen next."""
        while not self.queue.empty():
            self.queue.get_nowait()
        self.queue.put_nowait(_End(reason))


class TelemetryBroadcaster:
    """Owns the shared sampler and the subscriber set. Event-loop use only."""

    def __init__(self, service: TelemetryService, *, interval_s: float, max_subscribers: int,
                 heartbeat_s: float = HEARTBEAT_S, sample_timeout_s: float = SAMPLE_TIMEOUT_S,
                 max_duration_s: float = MAX_STREAM_DURATION_S) -> None:
        self._service = service
        self.interval_s = interval_s
        self.max_subscribers = max_subscribers
        self.heartbeat_s = heartbeat_s
        self.sample_timeout_s = sample_timeout_s
        self.max_duration_s = max_duration_s
        self._subscribers: set[_Subscriber] = set()
        self._sampler: Optional[asyncio.Task[None]] = None
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="aether-telemetry-stream")
        self._pending: Optional[Future[TelemetrySnapshot]] = None  # sample still running in the worker
        self._latest: Optional[_Reading] = None
        self._seq = 0
        self._closed = False

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    @property
    def sampling(self) -> bool:
        return self._sampler is not None and not self._sampler.done()

    def status(self) -> TelemetryStreamStatus:
        return TelemetryStreamStatus(
            subscribers=len(self._subscribers), max_subscribers=self.max_subscribers,
            sampling=self.sampling, stopped=self._service.stopped, interval_s=self.interval_s,
            heartbeat_s=self.heartbeat_s, max_duration_s=self.max_duration_s)

    def check_available(self) -> None:
        """Raises TelemetryStreamClosedError, TelemetryStoppedError or
        TelemetryStreamLimitError if a stream opened now would be refused.
        Called before the response starts, so refusals are ordinary HTTP errors."""
        if self._closed:
            raise TelemetryStreamClosedError()
        if self._service.stopped:
            raise TelemetryStoppedError()
        if len(self._subscribers) >= self.max_subscribers:
            raise TelemetryStreamLimitError()

    def subscribe(self) -> _Subscriber:
        """Raises like ``check_available``; starts the sampler if it is not running."""
        self.check_available()
        subscriber = _Subscriber()
        # A newcomer gets the last reading right away; its age travels with it.
        if self._latest is not None:
            subscriber.offer(self._latest)
        self._subscribers.add(subscriber)
        if not self.sampling:
            self._sampler = asyncio.get_running_loop().create_task(self._run(), name="telemetry-sampler")
        return subscriber

    def unsubscribe(self, subscriber: _Subscriber) -> None:
        self._subscribers.discard(subscriber)
        if not self._subscribers and self._sampler is not None:
            self._sampler.cancel()
            self._sampler = None
            self._latest = None  # nobody is watching; do not hand out an old reading later

    def end_all(self, reason: str) -> int:
        """Ends every open stream (each sends a final ``end`` event); returns how many."""
        subscribers = list(self._subscribers)
        for subscriber in subscribers:
            subscriber.end(reason)
            self.unsubscribe(subscriber)
        return len(subscribers)

    def stop_accepting(self) -> None:
        """Refuses new subscribers and ends open streams with reason ``shutdown``."""
        self._closed = True
        self.end_all("shutdown")

    async def close(self) -> None:
        """``stop_accepting``, then waits for the sampler task to finish."""
        sampler = self._sampler
        self.stop_accepting()
        if sampler is not None:
            await asyncio.gather(sampler, return_exceptions=True)
        # Do not wait for a hung sample; the worker thread exits when it returns.
        self._executor.shutdown(wait=False, cancel_futures=True)

    async def events(self) -> AsyncIterator[str]:
        """The SSE text of one stream. Unsubscribes when the client goes away.

        Subscribes on first iteration, not before: a response that never starts
        (client gone before the headers) then never holds a slot.
        """
        yield f"retry: {RETRY_MS}\n\n"
        try:
            subscriber = self.subscribe()
        except TelemetryStreamClosedError:
            yield _format_end("shutdown")
            return
        except TelemetryStoppedError:
            yield _format_end("emergency_stop")
            return
        except TelemetryStreamLimitError:  # slots filled after check_available()
            yield _format_end("subscriber_limit")
            return
        deadline = time.monotonic() + self.max_duration_s
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    yield _format_end("max_duration")
                    return
                try:
                    event = await asyncio.wait_for(subscriber.queue.get(),
                                                   timeout=min(self.heartbeat_s, remaining))
                except TimeoutError:
                    yield ": heartbeat\n\n"  # keeps proxies and idle timers from closing the stream
                    continue
                if isinstance(event, _End):
                    yield _format_end(event.reason)
                    return
                yield self._format(event)
        finally:
            # Runs on normal end, on client disconnect (the task is cancelled)
            # and on server shutdown.
            self.unsubscribe(subscriber)
            if subscriber.dropped:
                logger.info("telemetry stream subscriber fell behind", extra={"fields": {
                    "dropped_events": subscriber.dropped}})

    # ---------- sampler ----------

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        next_tick = loop.time()
        while True:
            self._publish(await self._sample_once())
            # Fixed cadence: the sample's own duration is not added to the interval.
            next_tick += self.interval_s
            now = loop.time()
            if next_tick < now:  # fell behind (slow sample): skip missed ticks, do not burst
                next_tick = now + self.interval_s
            await asyncio.sleep(next_tick - now)

    async def _sample_once(self) -> _Reading | _Failure:
        # A sample still running from an earlier tick (or an earlier sampler) is
        # awaited again instead of starting another: one worker, one sample.
        if self._pending is None or self._pending.done():
            self._pending = self._executor.submit(self._service.sample)
        waiter = asyncio.wrap_future(self._pending)
        # An abandoned wait (timeout, cancellation) must not log "exception never retrieved".
        waiter.add_done_callback(lambda f: f.cancelled() or f.exception())
        try:
            # shield: a timeout or cancellation abandons the wait, not the running sample.
            snapshot = await asyncio.wait_for(asyncio.shield(waiter), timeout=self.sample_timeout_s)
        except TimeoutError:
            logger.warning("telemetry stream sample timed out", extra={"fields": {
                "timeout_s": self.sample_timeout_s}})
            return self._failure("telemetry_timeout", "Hardware telemetry did not respond in time.")
        except TelemetryUnavailableError:
            return self._failure("telemetry_unavailable", "Hardware telemetry could not be collected.")
        except TelemetryStoppedError:  # stopped between ticks; stop() also ends the streams
            return self._failure("telemetry_stopped", "Telemetry monitoring is stopped.")
        except Exception:
            logger.exception("telemetry stream sample failed unexpectedly")
            return self._failure("telemetry_unavailable", "Hardware telemetry could not be collected.")
        try:
            reading = to_response(snapshot)
        except ValueError:
            logger.exception("telemetry snapshot does not match the response model")
            return self._failure("telemetry_unavailable", "Hardware telemetry could not be collected.")
        self._seq += 1
        self._latest = _Reading(self._seq, snapshot, reading)
        return self._latest

    def _failure(self, code: str, message: str) -> _Failure:
        self._seq += 1
        return _Failure(self._seq, code, message, datetime.now(timezone.utc))

    def _publish(self, event: _Event) -> None:
        for subscriber in list(self._subscribers):
            subscriber.offer(event)

    def _format(self, event: _Reading | _Failure) -> str:
        if isinstance(event, _Failure):
            data = {"code": event.code, "message": event.message, "at_utc": format_utc(event.at)}
            return _format_event("telemetry_error", data, event.seq)
        # Age is measured when the event is sent, not when it was sampled.
        live = LiveTelemetryResponse(**event.reading.model_dump(),
                                     freshness=freshness(event.snapshot, self._service.stale_after_s))
        return _format_event("telemetry", live.model_dump(), event.seq)


def _format_event(name: str, data: dict[str, object], seq: int) -> str:
    # Compact JSON has no newlines, so it fits on one "data:" line.
    return f"id: {seq}\nevent: {name}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


def _format_end(reason: str) -> str:
    return f"event: end\ndata: {json.dumps({'reason': reason})}\n\n"
