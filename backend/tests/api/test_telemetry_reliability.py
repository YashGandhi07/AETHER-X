"""Telemetry reliability: interval limits, retries, overlap, freshness, shutdown
and the write limit.

Collectors here are TEST DOUBLES returning SYNTHETIC snapshots (TEST FIXTURE
values) unless a test says it reads this machine. Tests using
``clean_test_db`` commit to the PostgreSQL TEST database.
"""

from __future__ import annotations

import math
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import pytest
from fastapi.testclient import TestClient

from aether_api.config import ConfigurationError, Settings
from aether_api.database import Database
from aether_api.main import create_app
from aether_api.system_info import SystemInfoProvider
from aether_api.telemetry import (
    COLLECT_ATTEMPTS,
    TelemetryService,
    TelemetryUnavailableError,
    freshness,
)
from aether_api.telemetry_store import TelemetryRateLimitError, TelemetryStore
from aether_telemetry import DEFAULT_CPU_SAMPLE_S, Metric, TelemetrySnapshot, collect

from ..fixtures import synthetic_snapshot
from .conftest import CountingFetch
from .local_token_support import operator_client


class ScriptedCollector:
    """TEST DOUBLE: returns synthetic snapshots stamped "now", raises the
    queued errors first, and records how many calls ran at the same time."""

    def __init__(self, errors: list[Exception] | None = None, duration_s: float = 0.0,
                 **overrides: Any) -> None:
        self.errors = list(errors or [])
        self.duration_s = duration_s
        self.overrides = overrides
        self.calls = 0
        self.running = 0
        self.max_running = 0
        self._lock = threading.Lock()

    def __call__(self) -> TelemetrySnapshot:
        with self._lock:
            self.calls += 1
            self.running += 1
            self.max_running = max(self.max_running, self.running)
        try:
            time.sleep(self.duration_s)
            if self.errors:
                raise self.errors.pop(0)
            return synthetic_snapshot(collected_at=datetime.now(timezone.utc), **self.overrides)
        finally:
            with self._lock:
                self.running -= 1


# ---------- interval limits ----------


@pytest.mark.parametrize("raw", ["0.5", "0", "-2", "60.1", "nan", "inf", "fast"])
def test_invalid_telemetry_interval_is_rejected_at_startup(raw: str) -> None:
    with pytest.raises(ConfigurationError, match="(?i)telemetry"):
        Settings.from_environment({"AETHER_TELEMETRY_INTERVAL_S": raw})


@pytest.mark.parametrize(("raw", "interval", "stale_after"), [
    (None, 2.0, 4.0), ("1", 1.0, 2.0), ("60", 60.0, 120.0), (" 5.5 ", 5.5, 11.0)])
def test_valid_telemetry_interval(raw: str | None, interval: float, stale_after: float) -> None:
    settings = Settings.from_environment({} if raw is None else {"AETHER_TELEMETRY_INTERVAL_S": raw})
    assert (settings.telemetry_interval_s, settings.telemetry_stale_after_s) == (interval, stale_after)


# ---------- failures and bounded retries ----------


def test_transient_collector_failure_is_retried_once() -> None:
    collector = ScriptedCollector(errors=[OSError("temporary sysctl failure")])
    snapshot = TelemetryService(collector).sample()
    assert collector.calls == 2 and snapshot.cpu_utilization.value == 12.5


def test_persistent_failure_stops_after_bounded_attempts() -> None:
    collector = ScriptedCollector(errors=[OSError("down")] * 10)
    started = time.perf_counter()
    with pytest.raises(TelemetryUnavailableError):
        TelemetryService(collector).sample()
    assert collector.calls == COLLECT_ATTEMPTS == 2
    assert time.perf_counter() - started < 1.0


def test_unavailable_metric_is_data_not_a_failure() -> None:
    collector = ScriptedCollector(cpu_utilization=Metric(None, "percent", "not supported (AccessDenied)"))
    snapshot = TelemetryService(collector).sample()
    assert collector.calls == 1  # not retried
    assert snapshot.cpu_utilization.value is None and snapshot.cpu_utilization.error


def test_failed_sensor_over_http_is_reported_not_invented(fetch: CountingFetch) -> None:
    collector = ScriptedCollector(memory_available=Metric(None, "bytes", "not reported by the operating system"))
    app = create_app(Settings(), SystemInfoProvider(fetch), telemetry_service=TelemetryService(collector))
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        body = client.get("/api/v1/telemetry/current").json()
    assert body["memory"]["available"] == {"value": None, "unit": "bytes", "available": False,
                                           "error": "not reported by the operating system"}
    assert body["memory"]["total"]["available"] is True


# ---------- no overlapping hardware samples ----------


def test_current_record_and_sample_never_overlap() -> None:
    collector = ScriptedCollector(duration_s=0.05)
    service = TelemetryService(collector)
    threads = [threading.Thread(target=service.current) for _ in range(4)]
    threads += [threading.Thread(target=service.sample) for _ in range(3)]
    threads.append(threading.Thread(target=lambda: service.record(3, 0.0)))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert collector.max_running == 1  # one CPU window at a time, whatever the caller
    assert 3 + 3 + 1 <= collector.calls <= 3 + 3 + 4


# ---------- freshness ----------


def test_fresh_and_stale_readings_are_distinguished() -> None:
    snapshot = synthetic_snapshot(collected_at=datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc))
    fresh = freshness(snapshot, 4.0, now=snapshot.collected_at + timedelta(seconds=1.5))
    stale = freshness(snapshot, 4.0, now=snapshot.collected_at + timedelta(seconds=4.001))
    assert (fresh.age_s, fresh.stale) == (1.5, False)
    assert (stale.age_s, stale.stale) == (4.001, True)
    exactly = freshness(snapshot, 4.0, now=snapshot.collected_at + timedelta(seconds=4))
    assert exactly.stale is False


def test_live_reading_reports_its_age_and_keeps_its_timestamp(fetch: CountingFetch) -> None:
    app = create_app(Settings(telemetry_interval_s=3.0), SystemInfoProvider(fetch),
                     telemetry_service=TelemetryService(ScriptedCollector(), stale_after_s=6.0))
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        body = client.get("/api/v1/telemetry/current").json()
    assert body["freshness"]["stale"] is False and body["freshness"]["stale_after_s"] == 6.0
    assert 0 <= body["freshness"]["age_s"] < 1.0
    collected = datetime.fromisoformat(body["collected_at_utc"].replace("Z", "+00:00"))
    assert datetime.now(timezone.utc) - collected < timedelta(seconds=1)


def test_default_app_derives_stale_threshold_from_interval(fetch: CountingFetch) -> None:
    app = create_app(Settings(telemetry_interval_s=5.0), SystemInfoProvider(fetch))
    assert app.state.telemetry_service.stale_after_s == 10.0


# ---------- shutdown and cancellation ----------


def _in_thread(target: Callable[[], Any]) -> tuple[threading.Thread, dict[str, Any]]:
    outcome: dict[str, Any] = {}

    def run() -> None:
        try:
            outcome["result"] = target()
        except Exception as exc:
            outcome["error"] = exc

    thread = threading.Thread(target=run)
    thread.start()
    return thread, outcome


def test_close_interrupts_a_recording_pause() -> None:
    collector = ScriptedCollector()
    service = TelemetryService(collector)
    thread, outcome = _in_thread(lambda: service.record(3, 10.0))  # would take 20 s
    time.sleep(0.2)
    started = time.perf_counter()
    service.close()
    thread.join(timeout=5)
    assert not thread.is_alive() and time.perf_counter() - started < 1.0
    assert isinstance(outcome.get("error"), TelemetryUnavailableError)  # no partial batch returned
    assert collector.calls == 1


def test_close_interrupts_a_retry_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    import aether_api.telemetry as telemetry_module
    monkeypatch.setattr(telemetry_module, "RETRY_PAUSE_S", 10.0)  # a pause long enough to notice
    collector = ScriptedCollector(errors=[OSError("down")])
    service = TelemetryService(collector)
    thread, outcome = _in_thread(service.sample)
    time.sleep(0.2)  # first attempt has failed; now in the retry pause
    started = time.perf_counter()
    service.close()
    thread.join(timeout=5)
    assert not thread.is_alive() and time.perf_counter() - started < 1.0
    assert isinstance(outcome.get("error"), TelemetryUnavailableError)
    assert collector.calls == 1  # the retry never ran


def test_app_shutdown_closes_the_telemetry_service(fetch: CountingFetch) -> None:
    service = TelemetryService(ScriptedCollector())
    app = create_app(Settings(), SystemInfoProvider(fetch), telemetry_service=service)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        assert client.get("/api/v1/telemetry/current").status_code == 200
    with pytest.raises(TelemetryUnavailableError):
        service.sample()


# ---------- write limit ----------


def test_write_limit_rejects_the_whole_batch(clean_test_db: Database) -> None:
    store = TelemetryStore(clean_test_db, max_samples_per_hour=3)
    now = datetime.now(timezone.utc)
    store.save([synthetic_snapshot(collected_at=now - timedelta(seconds=s)) for s in (10, 9)])
    with pytest.raises(TelemetryRateLimitError, match="2 readings saved in the last hour; limit is 3"):
        store.save([synthetic_snapshot(collected_at=now - timedelta(seconds=s)) for s in (8, 7)])
    store.save([synthetic_snapshot(collected_at=now - timedelta(seconds=6))])  # exactly at the limit
    other = synthetic_snapshot(device_id="f" * 32, collected_at=now)
    store.save([other])  # the limit is per device
    page = store.history(device_id=None, since=None, until=None, limit=10, offset=0)
    assert page.total == 4


def test_write_limit_over_http(clean_test_db: Database, fetch: CountingFetch) -> None:
    app = create_app(Settings(), SystemInfoProvider(fetch), database=clean_test_db,
                     telemetry_service=TelemetryService(ScriptedCollector()),
                     telemetry_store=TelemetryStore(clean_test_db, max_samples_per_hour=2))
    with operator_client(app) as client:
        assert client.post("/api/v1/telemetry/samples", json={"count": 2, "interval_s": 0}).status_code == 201
        limited = client.post("/api/v1/telemetry/samples", json={"count": 1})
        history = client.get("/api/v1/telemetry/history").json()
    assert limited.status_code == 429 and limited.json()["error"]["code"] == "telemetry_rate_limited"
    assert limited.headers["Retry-After"] == "60" and history["total"] == 2


# ---------- resource usage (real hardware) ----------


def test_real_sampling_mostly_sleeps() -> None:
    # psutil measures CPU load by comparing counters across the window and
    # sleeps in between, so a 0.5 s reading should cost only milliseconds of CPU.
    service = TelemetryService(lambda: collect(DEFAULT_CPU_SAMPLE_S))
    service.sample()  # warm-up: imports, device id lookup
    cpu_before, wall_before = time.process_time(), time.perf_counter()
    for _ in range(3):
        service.sample()
    cpu_s, wall_s = time.process_time() - cpu_before, time.perf_counter() - wall_before
    assert wall_s >= 3 * DEFAULT_CPU_SAMPLE_S
    assert cpu_s < 0.1, f"{cpu_s:.3f} s of CPU for {wall_s:.2f} s of sampling"
    assert not math.isnan(cpu_s)
