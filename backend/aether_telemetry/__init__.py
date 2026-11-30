"""Live hardware telemetry (CPU and memory) for this machine, via psutil.

Independent of the API and the database: ``collect()`` returns a typed
snapshot that callers can serialize, store or stream.
"""

from .collector import (
    DEFAULT_CPU_SAMPLE_S,
    MAX_CPU_SAMPLE_S,
    MIN_CPU_SAMPLE_S,
    SCHEMA_ID,
    Metric,
    TelemetrySnapshot,
    collect,
)
from .device import DeviceId, derive_device_id, device_id

__all__ = [
    "DEFAULT_CPU_SAMPLE_S",
    "MAX_CPU_SAMPLE_S",
    "MIN_CPU_SAMPLE_S",
    "SCHEMA_ID",
    "DeviceId",
    "Metric",
    "TelemetrySnapshot",
    "collect",
    "derive_device_id",
    "device_id",
]
