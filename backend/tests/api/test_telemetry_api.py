"""GET /api/v1/telemetry/current.

Most tests inject a collector returning SYNTHETIC snapshots (TEST_FIXTURE
values, not measurements). ``test_real_reading_over_http`` uses the real
collector and reads this machine.
"""

from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Iterator

import pytest
from fastapi.testclient import TestClient

from aether_api.config import Settings
from aether_api.main import create_app
from aether_api.system_info import SystemInfoProvider
from aether_api.telemetry import TelemetryService
from aether_telemetry import SCHEMA_ID, Metric, TelemetrySnapshot

from .conftest import CountingFetch

URL = "/api/v1/telemetry/current"
GIB = 1024 ** 3


def synthetic_snapshot(**overrides: Any) -> TelemetrySnapshot:
    """TEST FIXTURE: placeholder values in the collector's own types."""
    values: dict[str, Any] = dict(
        schema=SCHEMA_ID, collected_at=datetime(2000, 1, 1, 0, 0, 0, 500000, tzinfo=timezone.utc),
        device_id="0" * 32, device_id_error=None, cpu_sample_s=0.5,
        cpu_utilization=Metric(12.5, "percent"), cpu_logical_count=Metric(8, "count"),
        memory_total=Metric(16 * GIB, "bytes"), memory_available=Metric(4 * GIB, "bytes"),
        memory_utilization=Metric(75.0, "percent"), uptime=Metric(3600.25, "seconds"))
    values.update(overrides)
    return TelemetrySnapshot(**values)


class FakeCollector:
    """TEST DOUBLE for aether_telemetry.collect: counts calls, can fail or block."""

    def __init__(self, snapshot: Callable[[], TelemetrySnapshot] = synthetic_snapshot) -> None:
        self.snapshot = snapshot
        self.calls = 0
        self.error: Exception | None = None
        self.started = threading.Event()
        self.release: threading.Event | None = None  # when set, each call waits for it

    def __call__(self) -> TelemetrySnapshot:
        self.calls += 1
        self.started.set()
        if self.release is not None:
            assert self.release.wait(timeout=10)
        if self.error is not None:
            raise self.error
        return self.snapshot()


@pytest.fixture
def collector() -> FakeCollector:
    return FakeCollector()


def _client(fetch: CountingFetch, service: TelemetryService,
            host: str = "127.0.0.1") -> TestClient:
    app = create_app(Settings(log_level="DEBUG"), SystemInfoProvider(fetch), telemetry_service=service)
    return TestClient(app, raise_server_exceptions=False, client=(host, 50000))


@pytest.fixture
def telemetry_client(fetch: CountingFetch, collector: FakeCollector) -> Iterator[TestClient]:
    with _client(fetch, TelemetryService(collector)) as client:
        yield client


# ---------- successful readings and schema ----------


def test_reading_has_values_units_device_and_timestamp(telemetry_client: TestClient) -> None:
    response = telemetry_client.get(URL)
    assert response.status_code == 200
    assert response.json() == {
        "collected_at_utc": "2000-01-01T00:00:00.500000Z",
        "device": {"id": "0" * 32, "available": True, "error": None},
        "cpu": {
            "utilization": {"value": 12.5, "unit": "percent", "available": True, "error": None},
            "logical_count": {"value": 8, "unit": "count", "available": True, "error": None},
            "sample_window_s": 0.5,
        },
        "memory": {
            "total": {"value": 16 * GIB, "unit": "bytes", "available": True, "error": None},
            "available": {"value": 4 * GIB, "unit": "bytes", "available": True, "error": None},
            "utilization": {"value": 75.0, "unit": "percent", "available": True, "error": None},
        },
        "uptime": {"value": 3600.25, "unit": "seconds", "available": True, "error": None},
    }


def test_openapi_documents_the_typed_schema(telemetry_client: TestClient) -> None:
    spec = telemetry_client.get("/openapi.json").json()
    operation = spec["paths"][URL]["get"]
    assert set(operation["responses"]) >= {"200", "403", "503"}
    schemas = spec["components"]["schemas"]
    assert set(schemas["TelemetryResponse"]["required"]) == {
        "collected_at_utc", "device", "cpu", "memory", "uptime"}
    units = {name: schemas[name]["properties"]["unit"]["const"]
             for name in ("PercentMetric", "CountMetric", "BytesMetric", "SecondsMetric")}
    assert units == {"PercentMetric": "percent", "CountMetric": "count",
                     "BytesMetric": "bytes", "SecondsMetric": "seconds"}


# ---------- unavailable metrics ----------


def test_unavailable_metrics_are_explicit_nulls(fetch: CountingFetch) -> None:
    collector = FakeCollector(lambda: synthetic_snapshot(
        cpu_utilization=Metric(None, "percent", "not supported or failed on this platform (AccessDenied)"),
        uptime=Metric(None, "seconds", "implausible value rejected: -5.0 is not a finite non-negative number"),
        device_id=None, device_id_error="no machine identifier source on TEST_FIXTURE"))
    with _client(fetch, TelemetryService(collector)) as client:
        body = client.get(URL).json()
    assert body["cpu"]["utilization"] == {
        "value": None, "unit": "percent", "available": False,
        "error": "not supported or failed on this platform (AccessDenied)"}
    assert body["uptime"]["value"] is None and body["uptime"]["available"] is False
    assert body["device"] == {"id": None, "available": False,
                              "error": "no machine identifier source on TEST_FIXTURE"}
    assert body["memory"]["total"]["available"] is True  # other metrics unaffected


# ---------- failures ----------


def test_collector_failure_returns_safe_503(telemetry_client: TestClient,
                                            collector: FakeCollector) -> None:
    collector.error = RuntimeError("psutil exploded at /secret/path")
    response = telemetry_client.get(URL)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "telemetry_unavailable"
    assert "/secret/path" not in response.text and "RuntimeError" not in response.text

    collector.error = None  # failures are not cached
    assert telemetry_client.get(URL).status_code == 200


def test_unit_mismatch_fails_instead_of_mislabelling(fetch: CountingFetch) -> None:
    collector = FakeCollector(lambda: synthetic_snapshot(memory_total=Metric(16.0, "GiB")))
    with _client(fetch, TelemetryService(collector)) as client:
        response = client.get(URL)
    assert response.status_code == 503 and response.json()["error"]["code"] == "telemetry_unavailable"


# ---------- concurrency ----------


def test_sampling_does_not_block_the_event_loop(telemetry_client: TestClient,
                                                collector: FakeCollector) -> None:
    collector.release = threading.Event()
    result: dict[str, int] = {}
    worker = threading.Thread(target=lambda: result.update(status=telemetry_client.get(URL).status_code))
    worker.start()
    try:
        assert collector.started.wait(timeout=10)  # telemetry is now mid-sample
        started = time.perf_counter()
        assert telemetry_client.get("/api/v1/health").status_code == 200
        assert time.perf_counter() - started < 1.0
        assert "status" not in result  # health answered while telemetry was still sampling
    finally:
        collector.release.set()
        worker.join(timeout=10)
    assert result["status"] == 200


def test_concurrent_requests_share_one_sample(telemetry_client: TestClient,
                                              collector: FakeCollector) -> None:
    collector.release = threading.Event()
    statuses: list[int] = []
    bodies: list[dict[str, Any]] = []

    def request() -> None:
        response = telemetry_client.get(URL)
        statuses.append(response.status_code)
        bodies.append(response.json())

    first = threading.Thread(target=request)
    first.start()
    assert collector.started.wait(timeout=10)
    waiting = [threading.Thread(target=request) for _ in range(4)]
    for thread in waiting:
        thread.start()
    time.sleep(0.2)  # let the extra requests queue behind the in-flight sample
    collector.release.set()
    for thread in (first, *waiting):
        thread.join(timeout=10)

    assert statuses == [200] * 5 and collector.calls == 1
    assert all(body == bodies[0] for body in bodies)
    collector.release = None
    telemetry_client.get(URL)
    assert collector.calls == 2  # a later request takes a fresh sample


# ---------- access ----------


@pytest.mark.parametrize("host", ["testclient", "203.0.113.5", "192.168.1.20"])
def test_remote_clients_are_refused(fetch: CountingFetch, collector: FakeCollector, host: str) -> None:
    with _client(fetch, TelemetryService(collector), host=host) as remote:
        response = remote.get(URL)
    assert response.status_code == 403 and response.json()["error"]["code"] == "local_only"
    assert collector.calls == 0


def test_foreign_origin_is_refused(telemetry_client: TestClient, collector: FakeCollector) -> None:
    response = telemetry_client.get(URL, headers={"Origin": "https://evil.example"})
    assert response.status_code == 403 and response.json()["error"]["code"] == "origin_not_allowed"
    allowed = telemetry_client.get(URL, headers={"Origin": "http://localhost:3000"})
    assert allowed.status_code == 200 and collector.calls == 1


def test_only_get_is_allowed(telemetry_client: TestClient) -> None:
    assert telemetry_client.post(URL).status_code == 405


# ---------- real hardware ----------


def test_real_reading_over_http(fetch: CountingFetch) -> None:
    with _client(fetch, TelemetryService()) as client:
        started = datetime.now(timezone.utc)
        response = client.get(URL)
    assert response.status_code == 200
    body = response.json()
    collected = datetime.fromisoformat(body["collected_at_utc"].replace("Z", "+00:00"))
    assert started <= collected <= datetime.now(timezone.utc)
    metrics = [body["cpu"]["utilization"], body["cpu"]["logical_count"], body["uptime"],
               *(body["memory"][k] for k in ("total", "available", "utilization"))]
    assert all(m["available"] and m["value"] is not None for m in metrics), metrics
    assert 0 <= body["cpu"]["utilization"]["value"] <= 100
    assert body["cpu"]["logical_count"]["value"] == os.cpu_count()
    assert 0 < body["memory"]["available"]["value"] <= body["memory"]["total"]["value"]
    assert body["cpu"]["sample_window_s"] == 0.5
