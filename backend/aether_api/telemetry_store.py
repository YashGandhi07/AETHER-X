"""Saved telemetry: snapshots from aether_telemetry in, history out.

``save`` stores a batch of snapshots in ONE transaction: every reading of a
recording is saved, or none is. Values are stored as measured; an
unavailable metric is stored as NULL with its reason (never as 0), and the
database's CHECK constraints enforce both the ranges and that pairing.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import Select, func, select, text
from sqlalchemy.orm import Session

from aether_telemetry import SCHEMA_ID, Metric, TelemetrySnapshot

from .database import Database
from .db_models import TELEMETRY_METRIC_COLUMNS, TelemetrySample
from .models import TelemetrySampleModel
from .telemetry import format_utc, to_response

# The unit each column stores. A snapshot reporting a different unit is
# rejected rather than saved into a column that would mislabel it.
METRIC_UNITS: dict[str, str] = {
    "cpu_utilization": "percent",
    "cpu_logical_count": "count",
    "memory_total": "bytes",
    "memory_available": "bytes",
    "memory_utilization": "percent",
    "uptime": "seconds",
}
# A real check, not an assert, so it also runs under `python -O`.
if METRIC_UNITS.keys() != TELEMETRY_METRIC_COLUMNS.keys():
    raise RuntimeError("METRIC_UNITS is out of sync with TELEMETRY_METRIC_COLUMNS")


# One saved reading every 2 s per device, sustained. Recording is explicit and
# bounded per request, but nothing else stops a client from calling it in a
# loop; this cap keeps the table's growth predictable (see README: retention).
MAX_SAMPLES_PER_DEVICE_PER_HOUR = 1800


class TelemetryRateLimitError(Exception):
    """Saving would exceed the per-device hourly write limit."""


class DeviceIdUnavailableError(Exception):
    """A reading has no device id, so it cannot be attributed and is not saved."""


@dataclass(frozen=True)
class TelemetryPage:
    rows: list[TelemetrySample]
    total: int


class TelemetryStore:
    def __init__(self, database: Database,
                 max_samples_per_hour: int = MAX_SAMPLES_PER_DEVICE_PER_HOUR) -> None:
        self._database = database
        self._max_per_hour = max_samples_per_hour

    def save(self, snapshots: Sequence[TelemetrySnapshot]) -> list[TelemetrySample]:
        """Saves all snapshots in one transaction and returns the stored rows.

        Raises DeviceIdUnavailableError or ValueError before touching the
        database if a snapshot cannot be stored faithfully,
        TelemetryRateLimitError if it would exceed the hourly write limit, and
        SQLAlchemyError if the database is unreachable or rejects a row.
        Nothing is saved in any of these cases.
        """
        rows = [to_row(snapshot) for snapshot in snapshots]
        with self._database.session() as session:
            for device_id in {row.device_id for row in rows}:
                self._check_write_limit(session, device_id,
                                        sum(row.device_id == device_id for row in rows))
            session.add_all(rows)
            session.flush()  # assigns ids and server defaults (recorded_at) before commit
            for row in rows:
                session.refresh(row)
        return rows

    def _check_write_limit(self, session: Session, device_id: str, adding: int) -> None:
        # Counted by recorded_at (the database clock), so a device with a
        # wrong clock cannot dodge the limit. Uses the device+time index's
        # first column; a recent-rows count is cheap at these volumes.
        recent = session.scalar(
            select(func.count()).select_from(TelemetrySample).where(
                TelemetrySample.device_id == device_id,
                TelemetrySample.recorded_at > func.now() - text("interval '1 hour'"))) or 0
        if recent + adding > self._max_per_hour:
            raise TelemetryRateLimitError(
                f"{recent} readings saved in the last hour; limit is {self._max_per_hour}")

    def history(self, *, device_id: Optional[str], since: Optional[datetime],
                until: Optional[datetime], limit: int, offset: int) -> TelemetryPage:
        """Readings matching the filters, newest first; ``since`` inclusive, ``until`` exclusive."""
        matching: Select[tuple[TelemetrySample]] = select(TelemetrySample)
        if device_id is not None:
            matching = matching.where(TelemetrySample.device_id == device_id)
        if since is not None:
            matching = matching.where(TelemetrySample.collected_at >= since)
        if until is not None:
            matching = matching.where(TelemetrySample.collected_at < until)
        with self._database.session() as session:
            total = session.scalar(select(func.count()).select_from(matching.subquery())) or 0
            rows = list(session.scalars(
                matching.order_by(TelemetrySample.collected_at.desc(), TelemetrySample.id.desc())
                .limit(limit).offset(offset)))
        return TelemetryPage(rows=rows, total=total)


# ---------- mapping ----------


def to_row(snapshot: TelemetrySnapshot) -> TelemetrySample:
    if snapshot.device_id is None:
        raise DeviceIdUnavailableError(snapshot.device_id_error or "device id unavailable")
    values: dict[str, object] = {}
    reasons: dict[str, str] = {}
    for metric_name, column in TELEMETRY_METRIC_COLUMNS.items():
        metric: Metric = getattr(snapshot, metric_name)  # type: ignore[type-arg]
        if metric.unit != METRIC_UNITS[metric_name]:
            raise ValueError(f"{metric_name} is in {metric.unit!r}, expected {METRIC_UNITS[metric_name]!r}")
        values[column] = metric.value
        if metric.value is None:
            reasons[metric_name] = metric.error or "unavailable"
    return TelemetrySample(device_id=snapshot.device_id, collected_at=snapshot.collected_at,
                           cpu_sample_s=snapshot.cpu_sample_s, unavailable_reasons=reasons, **values)


def to_snapshot(row: TelemetrySample) -> TelemetrySnapshot:
    """The stored reading as the collector's own type, so the API maps it like a live one."""
    metrics = {name: Metric(getattr(row, column), METRIC_UNITS[name], row.unavailable_reasons.get(name))
               for name, column in TELEMETRY_METRIC_COLUMNS.items()}
    return TelemetrySnapshot(
        schema=SCHEMA_ID, collected_at=row.collected_at.astimezone(timezone.utc),
        device_id=row.device_id, device_id_error=None, cpu_sample_s=row.cpu_sample_s,
        **metrics)  # type: ignore[arg-type]


def to_sample_model(row: TelemetrySample) -> TelemetrySampleModel:
    return TelemetrySampleModel(**to_response(to_snapshot(row)).model_dump(), id=row.id,
                                recorded_at_utc=format_utc(row.recorded_at))
