"""Saved telemetry: storage, constraints, recording and history.

Tests using ``clean_test_db`` COMMIT to the PostgreSQL TEST database (rows
are deleted first). Readings come from ``synthetic_snapshot`` (TEST FIXTURE
placeholder values) unless a test says it reads this machine. Database
failure tests point at a closed local port and need no server.
"""

from __future__ import annotations

import functools
import math
import os
import socket
import threading
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import func, inspect, select
from sqlalchemy.exc import IntegrityError

from aether_api.config import Settings
from aether_api.database import Database, DatabaseSettings
from aether_api.db_models import TelemetrySample
from aether_api.main import create_app
from aether_api.system_info import SystemInfoProvider
from aether_api.telemetry import TelemetryService
from aether_api.telemetry_store import DeviceIdUnavailableError, TelemetryStore
from aether_telemetry import DEFAULT_CPU_SAMPLE_S, Metric, TelemetrySnapshot, collect

from ..db_support import alembic_config
from ..fixtures import FIXTURE_DEVICE_ID, GIB, synthetic_snapshot
from .conftest import CountingFetch
from .local_token_support import operator_client

RECORD_URL = "/api/v1/telemetry/samples"
HISTORY_URL = "/api/v1/telemetry/history"
CURRENT_URL = "/api/v1/telemetry/current"
T0 = datetime(2000, 1, 1, tzinfo=timezone.utc)  # obviously synthetic
OTHER_DEVICE = "f" * 32


class SequenceCollector:
    """TEST DOUBLE for aether_telemetry.collect: synthetic snapshots one second
    apart (so each is a distinct reading), optionally failing or blocking."""

    def __init__(self, **overrides: Any) -> None:
        self.overrides = overrides
        self.calls = 0
        self.error: Exception | None = None
        self.started = threading.Event()
        self.release: threading.Event | None = None

    def __call__(self) -> TelemetrySnapshot:
        self.calls += 1
        self.started.set()
        if self.release is not None:
            assert self.release.wait(timeout=10)
        if self.error is not None:
            raise self.error
        return synthetic_snapshot(collected_at=T0 + timedelta(seconds=self.calls), **self.overrides)


def _count(database: Database) -> int:
    with database.session() as session:
        return session.scalar(select(func.count()).select_from(TelemetrySample)) or 0


def _client(database: Database, fetch: CountingFetch, collector: Any,
            host: str = "127.0.0.1") -> TestClient:
    app = create_app(Settings(log_level="DEBUG"), SystemInfoProvider(fetch), database=database,
                     telemetry_service=TelemetryService(collector),
                     telemetry_store=TelemetryStore(database))
    return operator_client(app, host, raise_server_exceptions=False)


@pytest.fixture
def collector() -> SequenceCollector:
    return SequenceCollector()


@pytest.fixture
def client(clean_test_db: Database, fetch: CountingFetch,
           collector: SequenceCollector) -> Iterator[TestClient]:
    with _client(clean_test_db, fetch, collector) as test_client:
        yield test_client


# ---------- storage ----------


def test_measured_zero_and_unavailable_stay_distinct(clean_test_db: Database) -> None:
    snapshot = synthetic_snapshot(
        cpu_utilization=Metric(0.0, "percent"),  # a real idle reading, not a missing one
        uptime=Metric(None, "seconds", "not supported or failed on this platform (AccessDenied)"))
    (row,) = TelemetryStore(clean_test_db).save([snapshot])

    with clean_test_db.session() as session:
        stored = session.get(TelemetrySample, row.id)
        assert stored is not None
        assert stored.cpu_utilization_percent == 0.0 and stored.uptime_s is None
        assert stored.unavailable_reasons == {
            "uptime": "not supported or failed on this platform (AccessDenied)"}
        assert stored.collected_at == snapshot.collected_at  # microseconds preserved
        assert stored.recorded_at.tzinfo is not None


def test_round_trip_through_history_matches_live_shape(client: TestClient,
                                                       clean_test_db: Database) -> None:
    snapshot = synthetic_snapshot(memory_total=Metric(None, "bytes", "not reported by the operating system"),
                                  memory_available=Metric(4 * GIB, "bytes"))
    TelemetryStore(clean_test_db).save([snapshot])
    (item,) = client.get(HISTORY_URL).json()["items"]
    assert item["collected_at_utc"] == "2000-01-01T00:00:00.500000Z"
    assert item["device"] == {"id": FIXTURE_DEVICE_ID, "available": True, "error": None}
    assert item["cpu"]["utilization"] == {"value": 12.5, "unit": "percent", "available": True, "error": None}
    assert item["memory"]["total"] == {"value": None, "unit": "bytes", "available": False,
                                       "error": "not reported by the operating system"}
    assert item["uptime"] == {"value": 3600.25, "unit": "seconds", "available": True, "error": None}
    assert isinstance(item["id"], int) and item["recorded_at_utc"].endswith("Z")


def test_batch_is_saved_in_one_transaction(clean_test_db: Database) -> None:
    good = synthetic_snapshot(collected_at=T0)
    duplicate = synthetic_snapshot(collected_at=T0)  # same device and instant
    with pytest.raises(IntegrityError, match="uq_telemetry_samples_device_id_collected_at"):
        TelemetryStore(clean_test_db).save([good, duplicate])
    assert _count(clean_test_db) == 0  # the valid first reading was rolled back too


def test_out_of_range_value_rolls_back_the_batch(clean_test_db: Database) -> None:
    # Bypasses the collector's own validation to test the database's guard.
    batch = [synthetic_snapshot(collected_at=T0),
             synthetic_snapshot(collected_at=T0 + timedelta(seconds=1),
                                cpu_utilization=Metric(150.0, "percent"))]
    with pytest.raises(IntegrityError, match="ck_telemetry_samples_cpu_utilization_range"):
        TelemetryStore(clean_test_db).save(batch)
    assert _count(clean_test_db) == 0


def test_reading_without_device_id_is_not_saved(clean_test_db: Database) -> None:
    with pytest.raises(DeviceIdUnavailableError):
        TelemetryStore(clean_test_db).save([synthetic_snapshot(device_id=None,
                                                               device_id_error="no source")])
    assert _count(clean_test_db) == 0


def test_mislabelled_unit_is_not_saved(clean_test_db: Database) -> None:
    with pytest.raises(ValueError, match="memory_total is in 'GiB'"):
        TelemetryStore(clean_test_db).save([synthetic_snapshot(memory_total=Metric(16, "GiB"))])
    assert _count(clean_test_db) == 0


# ---------- constraints (direct inserts) ----------

VALID_ROW: dict[str, Any] = dict(
    device_id=FIXTURE_DEVICE_ID, collected_at=T0, cpu_sample_s=0.5, cpu_utilization_percent=10.0,
    cpu_logical_count=8, memory_total_bytes=16 * GIB, memory_available_bytes=4 * GIB,
    memory_utilization_percent=75.0, uptime_s=60.0, unavailable_reasons={})


@pytest.mark.parametrize(("overrides", "constraint"), [
    ({"device_id": "ABC"}, "device_id_format"),
    ({"device_id": "0" * 31}, "device_id_format"),
    ({"cpu_sample_s": 0.05}, "cpu_sample_s_range"),
    ({"cpu_utilization_percent": math.nan}, "cpu_utilization_range"),
    ({"cpu_utilization_percent": -0.1}, "cpu_utilization_range"),
    ({"memory_utilization_percent": math.inf}, "memory_utilization_range"),
    ({"cpu_logical_count": 0}, "cpu_logical_count_positive"),
    ({"memory_total_bytes": 0, "memory_available_bytes": 0}, "memory_total_positive"),
    ({"memory_available_bytes": 17 * GIB}, "memory_available_valid"),
    ({"uptime_s": math.nan}, "uptime_finite_non_negative"),
    ({"uptime_s": None}, "unavailable_iff_reason"),                       # NULL without a reason
    ({"unavailable_reasons": {"uptime": "x"}}, "unavailable_iff_reason"),  # reason for a value
    ({"unavailable_reasons": []}, "unavailable_reasons_is_object"),
])
def test_database_rejects_invalid_rows(clean_test_db: Database, overrides: dict[str, Any],
                                       constraint: str) -> None:
    with pytest.raises(IntegrityError) as error, clean_test_db.session() as session:
        session.add(TelemetrySample(**{**VALID_ROW, **overrides}))
    assert error.value.orig.diag.constraint_name == f"ck_telemetry_samples_{constraint}"  # type: ignore[union-attr]
    assert _count(clean_test_db) == 0


def test_valid_row_with_unavailable_metric_is_accepted(clean_test_db: Database) -> None:
    with clean_test_db.session() as session:
        session.add(TelemetrySample(**{**VALID_ROW, "uptime_s": None,
                                       "unavailable_reasons": {"uptime": "not supported"}}))
    assert _count(clean_test_db) == 1


def test_migration_0002_downgrades_without_touching_experiment_tables(
        committed_test_db: Database) -> None:
    with committed_test_db.engine.connect() as connection:
        transaction = connection.begin()  # transactional DDL: rolled back below
        try:
            command.downgrade(alembic_config(connection), "0001")
            tables = set(inspect(connection).get_table_names())
            assert "telemetry_samples" not in tables
            assert {"environments", "benchmark_runs", "experiments", "timing_samples"} <= tables
            command.upgrade(alembic_config(connection), "head")
            assert "telemetry_samples" in set(inspect(connection).get_table_names())
        finally:
            transaction.rollback()


# ---------- recording (POST /telemetry/samples) ----------


def test_recording_saves_fresh_readings(client: TestClient, clean_test_db: Database,
                                        collector: SequenceCollector) -> None:
    response = client.post(RECORD_URL, json={"count": 3, "interval_s": 0})
    assert response.status_code == 201
    items = response.json()["items"]
    assert [item["collected_at_utc"] for item in items] == [
        "2000-01-01T00:00:01.000000Z", "2000-01-01T00:00:02.000000Z", "2000-01-01T00:00:03.000000Z"]
    assert collector.calls == 3 and _count(clean_test_db) == 3
    assert client.get(HISTORY_URL).json()["items"] == items[::-1]  # history is newest first


def test_current_never_writes(client: TestClient, clean_test_db: Database) -> None:
    for _ in range(3):
        assert client.get(CURRENT_URL).status_code == 200
    assert _count(clean_test_db) == 0


@pytest.mark.parametrize("body", [
    {"count": 0}, {"count": 11}, {"count": "3"}, {"count": 2.0},
    {"interval_s": -0.1}, {"interval_s": 10.5},
    {"count": 10, "interval_s": 7.0},  # 10 * 0.5 + 9 * 7 = 68 s > 60 s
    {"count": 1, "every": 5},           # unknown field
])
def test_invalid_recording_requests_take_no_readings(client: TestClient, collector: SequenceCollector,
                                                     body: dict[str, Any]) -> None:
    response = client.post(RECORD_URL, json=body)
    assert response.status_code == 422 and response.json()["error"]["code"] == "validation_error"
    assert collector.calls == 0


def test_one_recording_at_a_time(client: TestClient, collector: SequenceCollector) -> None:
    collector.release = threading.Event()
    first: dict[str, int] = {}
    worker = threading.Thread(target=lambda: first.update(
        status=client.post(RECORD_URL, json={"count": 1}).status_code))
    worker.start()
    try:
        assert collector.started.wait(timeout=10)
        busy = client.post(RECORD_URL, json={"count": 1})
        assert busy.status_code == 429 and busy.json()["error"]["code"] == "telemetry_busy"
        assert busy.headers["Retry-After"] == "5"
    finally:
        collector.release.set()
        worker.join(timeout=10)
    assert first["status"] == 201


def test_collector_failure_saves_nothing(client: TestClient, clean_test_db: Database,
                                         collector: SequenceCollector) -> None:
    collector.error = RuntimeError("psutil failed at /secret/path")
    response = client.post(RECORD_URL, json={"count": 2, "interval_s": 0})
    assert response.status_code == 503 and response.json()["error"]["code"] == "telemetry_unavailable"
    assert "/secret/path" not in response.text and _count(clean_test_db) == 0


def test_missing_device_id_returns_503(clean_test_db: Database, fetch: CountingFetch) -> None:
    collector = SequenceCollector(device_id=None, device_id_error="no machine identifier source")
    with _client(clean_test_db, fetch, collector) as client:
        response = client.post(RECORD_URL, json={"count": 1})
    assert response.status_code == 503 and response.json()["error"]["code"] == "device_id_unavailable"
    assert _count(clean_test_db) == 0


# ---------- history (GET /telemetry/history) ----------


def _save_readings(database: Database, device: str, seconds: list[int]) -> None:
    TelemetryStore(database).save([synthetic_snapshot(device_id=device, collected_at=T0 + timedelta(seconds=s))
                                   for s in seconds])


def test_empty_history(client: TestClient) -> None:
    assert client.get(HISTORY_URL).json() == {
        "items": [], "total": 0, "limit": 100, "offset": 0,
        "device_id": None, "since_utc": None, "until_utc": None}


def test_history_filters_and_paginates(client: TestClient, clean_test_db: Database) -> None:
    _save_readings(clean_test_db, FIXTURE_DEVICE_ID, [0, 10, 20, 30])
    _save_readings(clean_test_db, OTHER_DEVICE, [5, 15])

    def times(params: dict[str, Any]) -> tuple[int, list[str]]:
        body = client.get(HISTORY_URL, params=params).json()
        return body["total"], [item["collected_at_utc"][17:19] for item in body["items"]]

    assert times({}) == (6, ["30", "20", "15", "10", "05", "00"])
    assert times({"device_id": OTHER_DEVICE}) == (2, ["15", "05"])
    # since inclusive, until exclusive
    assert times({"device_id": FIXTURE_DEVICE_ID, "since": "2000-01-01T00:00:10Z",
                  "until": "2000-01-01T00:00:30Z"}) == (2, ["20", "10"])
    # time zones other than UTC are converted, not misread
    assert times({"since": "1999-12-31T19:00:20-05:00"}) == (2, ["30", "20"])
    assert times({"limit": 2, "offset": 1}) == (6, ["20", "15"])
    assert times({"device_id": "a" * 32}) == (0, [])

    body = client.get(HISTORY_URL, params={"device_id": OTHER_DEVICE, "since": "2000-01-01T00:00:00Z"}).json()
    assert (body["device_id"], body["since_utc"], body["until_utc"]) == (
        OTHER_DEVICE, "2000-01-01T00:00:00.000000Z", None)


@pytest.mark.parametrize("params", [
    {"device_id": "not-a-device"}, {"device_id": "A" * 32}, {"device_id": "0" * 33},
    {"limit": 0}, {"limit": 501}, {"offset": -1}, {"offset": 1_000_001},
    {"since": "2000-01-01T00:00:00"},  # no time zone
    {"since": "yesterday"},
    {"since": "2000-01-02T00:00:00Z", "until": "2000-01-01T00:00:00Z"},
    {"since": "2000-01-01T00:00:00Z", "until": "2000-01-01T00:00:00Z"},
])
def test_invalid_history_parameters(client: TestClient, params: dict[str, Any]) -> None:
    response = client.get(HISTORY_URL, params=params)
    assert response.status_code == 422 and response.json()["error"]["code"] == "validation_error"


# ---------- database unavailable and access ----------


def _closed_local_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def offline_client(fetch: CountingFetch, collector: SequenceCollector) -> Iterator[TestClient]:
    database = Database(DatabaseSettings(host="127.0.0.1", port=_closed_local_port(), connect_timeout_s=2))
    with _client(database, fetch, collector) as test_client:
        yield test_client


def test_database_outage_is_a_safe_503(offline_client: TestClient) -> None:
    recorded = offline_client.post(RECORD_URL, json={"count": 1})
    assert recorded.status_code == 503 and recorded.json()["error"]["code"] == "database_unavailable"
    history = offline_client.get(HISTORY_URL)
    assert history.status_code == 503 and history.json()["error"]["code"] == "database_unavailable"
    assert offline_client.get(CURRENT_URL).status_code == 200  # live readings need no database


@pytest.mark.parametrize(("method", "path"), [("get", HISTORY_URL), ("post", RECORD_URL)])
def test_remote_clients_are_refused(fetch: CountingFetch, collector: SequenceCollector,
                                    method: str, path: str) -> None:
    database = Database(DatabaseSettings(port=_closed_local_port()))
    with _client(database, fetch, collector, host="203.0.113.5") as remote:
        response = getattr(remote, method)(path, **({"json": {"count": 1}} if method == "post" else {}))
    assert response.status_code == 403 and response.json()["error"]["code"] == "local_only"
    assert collector.calls == 0


# ---------- real hardware ----------


def test_real_readings_are_saved_and_read_back(clean_test_db: Database, fetch: CountingFetch) -> None:
    with _client(clean_test_db, fetch, functools.partial(collect, DEFAULT_CPU_SAMPLE_S)) as client:
        saved = client.post(RECORD_URL, json={"count": 2, "interval_s": 0}).json()["items"]
        history = client.get(HISTORY_URL).json()
    assert len(saved) == 2 and history["total"] == 2 and history["items"] == saved[::-1]
    for item in saved:
        assert item["cpu"]["logical_count"]["value"] == os.cpu_count()
        assert item["memory"]["total"]["available"] and item["uptime"]["available"]
    with clean_test_db.session() as session:
        rows = session.scalars(select(TelemetrySample).order_by(TelemetrySample.collected_at)).all()
        assert [r.cpu_utilization_percent for r in rows] == [i["cpu"]["utilization"]["value"] for i in saved]
        assert [r.memory_available_bytes for r in rows] == [i["memory"]["available"]["value"] for i in saved]
