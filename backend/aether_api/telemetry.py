"""Live telemetry for the API: wraps ``aether_telemetry.collect`` and maps
its snapshot to the public response models.

Resource rules:

* One hardware sample at a time. Every path (``current``, ``record`` and the
  stream sampler) goes through ``sample()``, which holds a process-wide lock,
  so concurrent callers never run overlapping CPU windows: they queue instead
  of multiplying the sampler's CPU cost.
* Concurrent ``current`` calls share one sample: a call that waited for an
  in-flight sample gets that sample, which finished after the call arrived.
* Recording for history (``record``) takes its own fresh samples, one
  recording at a time, never a shared one (a shared sample would be saved
  twice).

Failure rules: a metric the collector cannot read is reported as unavailable
by the collector itself and is not an error. Only a failure of the collector
as a whole raises; that is retried once after a short pause (a transient
psutil or kernel error), then reported. There are no unbounded retries.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Optional

from aether_telemetry import DEFAULT_CPU_SAMPLE_S, Metric, TelemetrySnapshot, collect

from .models import (
    BytesMetric,
    CountMetric,
    CpuTelemetryModel,
    DeviceModel,
    FreshnessModel,
    LiveTelemetryResponse,
    MemoryTelemetryModel,
    PercentMetric,
    SecondsMetric,
    TelemetryResponse,
)

logger = logging.getLogger("aether.api.telemetry")

COLLECT_ATTEMPTS = 2       # first try plus one retry
RETRY_PAUSE_S = 0.25


class TelemetryUnavailableError(Exception):
    """The collector failed as a whole (individual metric failures do not raise)."""


class TelemetryBusyError(Exception):
    """Another recording is in progress."""


class TelemetryService:
    def __init__(self, collect_snapshot: Callable[[], TelemetrySnapshot] = (
                     lambda: collect(DEFAULT_CPU_SAMPLE_S)),
                 *, stale_after_s: float = 4.0) -> None:
        self._collect = collect_snapshot
        self.stale_after_s = stale_after_s
        self._sample_lock = threading.Lock()     # one hardware sample at a time
        self._current_lock = threading.Lock()    # shares a sample between current() calls
        self._latest: Optional[tuple[float, TelemetrySnapshot]] = None  # (finished, snapshot)
        self._record_lock = threading.Lock()     # one recording at a time
        self._closed = threading.Event()         # set on shutdown; interrupts pauses

    def close(self) -> None:
        """Stops new samples and interrupts pauses (retries, recording intervals)."""
        self._closed.set()

    def sample(self) -> TelemetrySnapshot:
        """One fresh snapshot, retried once if the collector fails as a whole.

        Blocks for the CPU window, plus any wait for another caller's sample.
        Raises TelemetryUnavailableError on failure or after ``close()``.
        """
        for attempt in range(1, COLLECT_ATTEMPTS + 1):
            if self._closed.is_set():
                raise TelemetryUnavailableError("telemetry service is shutting down")
            try:
                with self._sample_lock:
                    return self._collect()
            except Exception as exc:
                # Details stay in the server log; clients get a stable error.
                logger.warning("telemetry collection failed", exc_info=True, extra={"fields": {
                    "attempt": attempt, "max_attempts": COLLECT_ATTEMPTS}})
                if attempt == COLLECT_ATTEMPTS or self._closed.wait(RETRY_PAUSE_S):
                    raise TelemetryUnavailableError("telemetry collection failed") from exc
        raise AssertionError("unreachable")

    def current(self) -> LiveTelemetryResponse:
        """A fresh reading, or one that completed while this call waited for it.

        Raises TelemetryUnavailableError if collection fails.
        """
        requested = time.monotonic()
        with self._current_lock:
            if self._latest is None or self._latest[0] < requested:
                snapshot = self.sample()
                # Stamp the finish time only after sampling: waiters compare it with their arrival.
                self._latest = (time.monotonic(), snapshot)
            snapshot = self._latest[1]
        return to_live_response(snapshot, self.stale_after_s)

    def record(self, count: int, interval_s: float) -> list[TelemetrySnapshot]:
        """Takes ``count`` fresh snapshots, pausing ``interval_s`` between them.

        Blocks for roughly count * (CPU window) + (count - 1) * interval_s.
        Raises TelemetryBusyError if a recording is already running, or
        TelemetryUnavailableError if collection fails or the service shuts
        down mid-recording (nothing is returned, so nothing partial is saved).
        """
        if not self._record_lock.acquire(blocking=False):
            raise TelemetryBusyError()
        try:
            snapshots = []
            for index in range(count):
                if index and self._closed.wait(interval_s):
                    raise TelemetryUnavailableError("telemetry service is shutting down")
                snapshots.append(self.sample())
            return snapshots
        finally:
            self._record_lock.release()


def format_utc(value: datetime) -> str:
    """ISO 8601 in UTC, always with microseconds, e.g. 2026-11-13T03:40:13.080701Z.

    A fixed width keeps timestamps comparable as strings; isoformat() alone
    drops the fraction when it is zero.
    """
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def to_response(snapshot: TelemetrySnapshot) -> TelemetryResponse:
    return TelemetryResponse(
        collected_at_utc=format_utc(snapshot.collected_at),
        device=DeviceModel(id=snapshot.device_id, available=snapshot.device_id is not None,
                           error=snapshot.device_id_error),
        cpu=CpuTelemetryModel(
            utilization=PercentMetric(**_fields(snapshot.cpu_utilization)),
            logical_count=CountMetric(**_fields(snapshot.cpu_logical_count)),
            sample_window_s=snapshot.cpu_sample_s,
        ),
        memory=MemoryTelemetryModel(
            total=BytesMetric(**_fields(snapshot.memory_total)),
            available=BytesMetric(**_fields(snapshot.memory_available)),
            utilization=PercentMetric(**_fields(snapshot.memory_utilization)),
        ),
        uptime=SecondsMetric(**_fields(snapshot.uptime)),
    )


def freshness(snapshot: TelemetrySnapshot, stale_after_s: float,
              now: Optional[datetime] = None) -> FreshnessModel:
    """How old a reading is when it is sent. A reading older than
    ``stale_after_s`` is marked stale; it is never re-dated."""
    age_s = ((now or datetime.now(timezone.utc)) - snapshot.collected_at).total_seconds()
    return FreshnessModel(age_s=round(max(age_s, 0.0), 6), stale_after_s=stale_after_s,
                          stale=age_s > stale_after_s)


def to_live_response(snapshot: TelemetrySnapshot, stale_after_s: float,
                     now: Optional[datetime] = None) -> LiveTelemetryResponse:
    """Raises TelemetryUnavailableError if the snapshot does not fit the models."""
    try:
        reading = to_response(snapshot)
    except ValueError as exc:  # pydantic: e.g. a unit the model does not allow
        logger.exception("telemetry snapshot does not match the response model")
        raise TelemetryUnavailableError("telemetry snapshot is invalid") from exc
    return LiveTelemetryResponse(**reading.model_dump(),
                                 freshness=freshness(snapshot, stale_after_s, now))


def _fields(metric: Metric) -> dict[str, object]:  # type: ignore[type-arg]
    # The models' Literal units check that the collector reported the unit
    # this field promises; a mismatch fails loudly instead of mislabelling data.
    return {"value": metric.value, "unit": metric.unit, "available": metric.available,
            "error": metric.error}
