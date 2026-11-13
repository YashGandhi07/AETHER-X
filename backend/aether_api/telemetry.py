"""Live telemetry for the API: wraps ``aether_telemetry.collect`` and maps
its snapshot to the public response models.

Each collection blocks for the CPU sampling window. Concurrent requests share
one collection instead of each starting their own: a request that waited for
an in-flight sample gets that sample, which finished after the request
arrived and is therefore just as current. This keeps the number of blocked
worker threads, and the sampler's own CPU cost, bounded under polling.

Recording for history (``record``) is separate and explicit: a bounded
number of fresh samples, one recording at a time, never shared with
``current`` (a shared sample would be saved twice).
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
    MemoryTelemetryModel,
    PercentMetric,
    SecondsMetric,
    TelemetryResponse,
)

logger = logging.getLogger("aether.api.telemetry")


class TelemetryUnavailableError(Exception):
    """The collector failed as a whole (individual metric failures do not raise)."""


class TelemetryBusyError(Exception):
    """Another recording is in progress."""


class TelemetryService:
    def __init__(self, collect_snapshot: Callable[[], TelemetrySnapshot] = (
            lambda: collect(DEFAULT_CPU_SAMPLE_S))) -> None:
        self._collect = collect_snapshot
        self._lock = threading.Lock()
        self._latest: Optional[tuple[float, TelemetryResponse]] = None  # (finished, response)
        self._record_lock = threading.Lock()

    def current(self) -> TelemetryResponse:
        """Collects a fresh snapshot, or returns one that completed while this call waited.

        Raises TelemetryUnavailableError if collection fails unexpectedly.
        """
        requested = time.monotonic()
        with self._lock:
            if self._latest is not None and self._latest[0] >= requested:
                return self._latest[1]
            snapshot = self._collect_or_raise()
            try:
                response = to_response(snapshot)
            except ValueError as exc:  # pydantic: e.g. a unit the model does not allow
                logger.exception("telemetry snapshot does not match the response model")
                raise TelemetryUnavailableError() from exc
            self._latest = (time.monotonic(), response)
            return response

    def record(self, count: int, interval_s: float) -> list[TelemetrySnapshot]:
        """Takes ``count`` fresh snapshots, pausing ``interval_s`` between them.

        Blocks for roughly count * (CPU window) + (count - 1) * interval_s.
        Raises TelemetryBusyError if a recording is already running, or
        TelemetryUnavailableError if collection fails.
        """
        if not self._record_lock.acquire(blocking=False):
            raise TelemetryBusyError()
        try:
            snapshots = []
            for index in range(count):
                if index:
                    time.sleep(interval_s)
                snapshots.append(self._collect_or_raise())
            return snapshots
        finally:
            self._record_lock.release()

    def _collect_or_raise(self) -> TelemetrySnapshot:
        try:
            return self._collect()
        except Exception as exc:
            # The collector already turns per-metric failures into
            # unavailable values; reaching here means something broader
            # broke (e.g. psutil itself). Details stay in the server log.
            logger.exception("telemetry collection failed")
            raise TelemetryUnavailableError() from exc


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


def _fields(metric: Metric) -> dict[str, object]:  # type: ignore[type-arg]
    # The models' Literal units check that the collector reported the unit
    # this field promises; a mismatch fails loudly instead of mislabelling data.
    return {"value": metric.value, "unit": metric.unit, "available": metric.available,
            "error": metric.error}
