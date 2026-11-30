"""Live CPU and memory telemetry for this machine, read through psutil.

Every metric is collected independently: an unsupported or failing reading
becomes an unavailable ``Metric`` with a reason, and never stops the others.
Values are reported as read; a reading outside its possible range (e.g. a
utilization above 100 %) is marked unavailable rather than clamped.

CPU utilization is a rate, so it needs two snapshots of the CPU time
counters. psutil's non-blocking call compares against the previous call and
returns a meaningless 0.0 the first time, so this module always measures
over an explicit window (``cpu_sample_s``) and reports that window.

This module knows nothing about FastAPI or PostgreSQL; callers decide where
snapshots go.
"""

from __future__ import annotations

import math
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from types import ModuleType
from typing import Any, Callable, Generic, Optional, TypeVar

import psutil

from .device import DeviceId, device_id

SCHEMA_ID = "aether.telemetry.v1"
DEFAULT_CPU_SAMPLE_S = 0.5
# Shorter windows are dominated by scheduler noise; longer ones block callers.
MIN_CPU_SAMPLE_S = 0.1
MAX_CPU_SAMPLE_S = 5.0

T = TypeVar("T", int, float)

# Failures a metric read may raise on an unsupported or restricted platform.
_READ_ERRORS = (psutil.Error, OSError, NotImplementedError, AttributeError, RuntimeError)


@dataclass(frozen=True)
class Metric(Generic[T]):
    value: Optional[T]
    unit: str
    error: Optional[str] = None  # why the value is unavailable

    @property
    def available(self) -> bool:
        return self.value is not None


@dataclass(frozen=True)
class TelemetrySnapshot:
    schema: str
    collected_at: datetime          # UTC, when the CPU window ended and memory was read
    device_id: Optional[str]
    device_id_error: Optional[str]
    cpu_sample_s: float             # length of the CPU utilization window
    cpu_utilization: Metric[float]  # percent of all logical CPUs over the window
    cpu_logical_count: Metric[int]
    memory_total: Metric[int]
    memory_available: Metric[int]
    memory_utilization: Metric[float]
    uptime: Metric[float]           # wall-clock time since boot, sleep included

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready form: ISO 8601 UTC timestamp, each metric with value, unit and availability."""
        data = asdict(self)
        data["collected_at"] = self.collected_at.isoformat().replace("+00:00", "Z")
        for entry in data.values():
            if isinstance(entry, dict) and "unit" in entry:
                entry["available"] = entry["value"] is not None
        return data


def collect(cpu_sample_s: float = DEFAULT_CPU_SAMPLE_S, *, ps: ModuleType = psutil,
            device: Callable[[], DeviceId] = device_id,
            now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> TelemetrySnapshot:
    """Takes one snapshot. Blocks for ``cpu_sample_s`` seconds while measuring CPU load.

    ``ps``, ``device`` and ``now`` exist for tests; production callers use the defaults.
    Raises ValueError only for an invalid ``cpu_sample_s``; metric failures never raise.
    """
    if not (math.isfinite(cpu_sample_s) and MIN_CPU_SAMPLE_S <= cpu_sample_s <= MAX_CPU_SAMPLE_S):
        raise ValueError(f"cpu_sample_s must be in [{MIN_CPU_SAMPLE_S}, {MAX_CPU_SAMPLE_S}], "
                         f"got {cpu_sample_s!r}")

    # CPU first: memory and uptime are instantaneous, so reading them right
    # after the window keeps every value close to the one timestamp.
    cpu = _read(lambda: ps.cpu_percent(interval=cpu_sample_s), "percent", _percent)
    memory_total, memory_available, memory_utilization = _read_memory(ps)
    logical = _read(lambda: ps.cpu_count(logical=True), "count", _positive_int)
    # Boot time comes from the kernel (kern.boottime on macOS), so this is
    # wall-clock uptime including sleep, not time spent awake.
    uptime = _read(lambda: time.time() - ps.boot_time(), "seconds", _non_negative)
    identity = device()

    return TelemetrySnapshot(
        schema=SCHEMA_ID, collected_at=now(), device_id=identity.value,
        device_id_error=identity.error, cpu_sample_s=cpu_sample_s, cpu_utilization=cpu,
        cpu_logical_count=logical, memory_total=memory_total, memory_available=memory_available,
        memory_utilization=memory_utilization, uptime=uptime)


# ---------- reading and validation ----------


def _read(read: Callable[[], Any], unit: str, check: Callable[[Any], Optional[str]]) -> Metric[Any]:
    try:
        value = read()
    except _READ_ERRORS as exc:
        return Metric(None, unit, f"not supported or failed on this platform ({type(exc).__name__})")
    if value is None:  # psutil's documented way of saying "cannot be determined"
        return Metric(None, unit, "not reported by the operating system")
    if (problem := check(value)) is not None:
        return Metric(None, unit, f"implausible value rejected: {problem}")
    return Metric(value, unit)


def _read_memory(ps: ModuleType) -> tuple[Metric[int], Metric[int], Metric[float]]:
    # One virtual_memory() call, so total, available and utilization describe the same instant.
    try:
        memory = ps.virtual_memory()
    except _READ_ERRORS as exc:
        reason = f"not supported or failed on this platform ({type(exc).__name__})"
        return Metric(None, "bytes", reason), Metric(None, "bytes", reason), Metric(None, "percent", reason)

    total = _read(lambda: memory.total, "bytes", _positive_int)
    available = _read(lambda: memory.available, "bytes", _non_negative_int)
    if total.available and available.available and available.value > total.value:  # type: ignore[operator]
        available = Metric(None, "bytes", "implausible value rejected: available exceeds total")
    # psutil's percent is (total - available) / total, i.e. memory that cannot
    # be reclaimed without swapping; "used" alone would ignore reclaimable cache.
    utilization = _read(lambda: memory.percent, "percent", _percent)
    return total, available, utilization


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _percent(value: Any) -> Optional[str]:
    if not _is_number(value) or not math.isfinite(value) or not 0 <= value <= 100:
        return f"{value!r} is not a percentage in [0, 100]"
    return None


def _non_negative(value: Any) -> Optional[str]:
    if not _is_number(value) or not math.isfinite(value) or value < 0:
        return f"{value!r} is not a finite non-negative number"
    return None


def _non_negative_int(value: Any) -> Optional[str]:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        return f"{value!r} is not a non-negative integer"
    return None


def _positive_int(value: Any) -> Optional[str]:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        return f"{value!r} is not a positive integer"
    return None
