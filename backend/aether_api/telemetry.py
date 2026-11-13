"""Live telemetry for the API: wraps ``aether_telemetry.collect`` and maps
its snapshot to the public response models.

Each collection blocks for the CPU sampling window. Concurrent requests share
one collection instead of each starting their own: a request that waited for
an in-flight sample gets that sample, which finished after the request
arrived and is therefore just as current. This keeps the number of blocked
worker threads, and the sampler's own CPU cost, bounded under polling.
"""

from __future__ import annotations

import logging
import threading
import time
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


class TelemetryService:
    def __init__(self, collect_snapshot: Callable[[], TelemetrySnapshot] = (
            lambda: collect(DEFAULT_CPU_SAMPLE_S))) -> None:
        self._collect = collect_snapshot
        self._lock = threading.Lock()
        self._latest: Optional[tuple[float, TelemetryResponse]] = None  # (finished, response)

    def current(self) -> TelemetryResponse:
        """Collects a fresh snapshot, or returns one that completed while this call waited.

        Raises TelemetryUnavailableError if collection fails unexpectedly.
        """
        requested = time.monotonic()
        with self._lock:
            if self._latest is not None and self._latest[0] >= requested:
                return self._latest[1]
            try:
                response = to_response(self._collect())
            except Exception as exc:
                # The collector already turns per-metric failures into
                # unavailable values; reaching here means something broader
                # broke (e.g. psutil itself). Details stay in the server log.
                logger.exception("telemetry collection failed")
                raise TelemetryUnavailableError() from exc
            self._latest = (time.monotonic(), response)
            return response


def to_response(snapshot: TelemetrySnapshot) -> TelemetryResponse:
    return TelemetryResponse(
        collected_at_utc=snapshot.collected_at.isoformat().replace("+00:00", "Z"),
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
