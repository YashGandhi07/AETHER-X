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

from sqlalchemy import Select, func, select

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


class DeviceIdUnavailableError(Exception):
    """A reading has no device id, so it cannot be attributed and is not saved."""


@dataclass(frozen=True)
class TelemetryPage:
    rows: list[TelemetrySample]
    total: int


class TelemetryStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    def save(self, snapshots: Sequence[TelemetrySnapshot]) -> list[TelemetrySample]:
        """Saves all snapshots in one transaction and returns the stored rows.

        Raises DeviceIdUnavailableError or ValueError before touching the
        database if a snapshot cannot be stored faithfully, and SQLAlchemyError
        if the database is unreachable or rejects a row (nothing is saved).
        """
        rows = [to_row(snapshot) for snapshot in snapshots]
        with self._database.session() as session:
            session.add_all(rows)
            session.flush()  # assigns ids and server defaults (recorded_at) before commit
            for row in rows:
                session.refresh(row)
        return rows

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
