"""Tests for aether_telemetry.

Unit tests use ``FakePsutil``, a TEST DOUBLE returning SYNTHETIC readings
(placeholder values, not measurements) so failures and implausible values can
be produced on demand. The tests marked "real hardware" read this machine
through the actual psutil and cross-check it against independent sources.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import psutil
import pytest

import aether_telemetry.device as device_module
from aether_telemetry import (
    MAX_CPU_SAMPLE_S,
    MIN_CPU_SAMPLE_S,
    SCHEMA_ID,
    DeviceId,
    collect,
    derive_device_id,
    device_id,
)
from aether_telemetry.__main__ import main as cli_main
from aether_bench import ExecutableNotFoundError, run_system_info

FIXED_NOW = datetime(2000, 1, 1, tzinfo=timezone.utc)  # obviously synthetic
FIXTURE_DEVICE = DeviceId("0" * 32)
GIB = 1024 ** 3


@dataclass
class FakeMemory:
    total: Any = 16 * GIB
    available: Any = 4 * GIB
    percent: Any = 75.0


class FakePsutil:
    """TEST DOUBLE for the psutil functions the collector uses. Any attribute
    set to an exception instance makes that function raise it."""

    Error = psutil.Error

    def __init__(self, **overrides: Any) -> None:
        self.values: dict[str, Any] = dict(
            cpu_percent=12.5, cpu_count=8, virtual_memory=FakeMemory(),
            boot_time=time.time() - 3600.0)
        self.values.update(overrides)
        self.cpu_intervals: list[float] = []

    def _get(self, name: str) -> Any:
        value = self.values[name]
        if isinstance(value, BaseException):
            raise value
        return value

    def cpu_percent(self, interval: float | None = None) -> Any:
        self.cpu_intervals.append(interval)  # type: ignore[arg-type]
        return self._get("cpu_percent")

    def cpu_count(self, logical: bool = True) -> Any:
        assert logical
        return self._get("cpu_count")

    def virtual_memory(self) -> Any:
        return self._get("virtual_memory")

    def boot_time(self) -> Any:
        return self._get("boot_time")


def fake_collect(ps: FakePsutil, device: Callable[[], DeviceId] = lambda: FIXTURE_DEVICE,
                 cpu_sample_s: float = 0.5):  # type: ignore[no-untyped-def]
    return collect(cpu_sample_s, ps=ps, device=device, now=lambda: FIXED_NOW)  # type: ignore[arg-type]


# ---------- collection with synthetic readings ----------


def test_snapshot_reports_every_metric_with_units() -> None:
    ps = FakePsutil()
    snapshot = fake_collect(ps, cpu_sample_s=0.25)

    assert snapshot.schema == SCHEMA_ID and snapshot.collected_at == FIXED_NOW
    assert snapshot.device_id == "0" * 32 and snapshot.device_id_error is None
    assert ps.cpu_intervals == [0.25]  # always a blocking, explicit window
    assert snapshot.cpu_sample_s == 0.25
    readings = {name: (getattr(snapshot, name).value, getattr(snapshot, name).unit) for name in (
        "cpu_utilization", "cpu_logical_count", "memory_total", "memory_available",
        "memory_utilization")}
    assert readings == {
        "cpu_utilization": (12.5, "percent"), "cpu_logical_count": (8, "count"),
        "memory_total": (16 * GIB, "bytes"), "memory_available": (4 * GIB, "bytes"),
        "memory_utilization": (75.0, "percent")}
    assert snapshot.uptime.unit == "seconds" and 3600 <= snapshot.uptime.value < 3660  # type: ignore[operator]


def test_to_dict_is_json_with_availability_flags() -> None:
    data = json.loads(json.dumps(fake_collect(FakePsutil(cpu_count=None)).to_dict()))
    assert data["collected_at"] == "2000-01-01T00:00:00Z"
    assert data["cpu_utilization"] == {"value": 12.5, "unit": "percent", "error": None,
                                       "available": True}
    assert data["cpu_logical_count"]["available"] is False
    assert data["cpu_logical_count"]["value"] is None and data["cpu_logical_count"]["error"]


# ---------- unsupported metrics and failures ----------


@pytest.mark.parametrize("error", [
    psutil.AccessDenied(), NotImplementedError(), OSError("not supported"), RuntimeError("x"),
])
@pytest.mark.parametrize(("function", "metric"), [
    ("cpu_percent", "cpu_utilization"),
    ("cpu_count", "cpu_logical_count"),
    ("boot_time", "uptime"),
])
def test_one_failing_metric_does_not_affect_the_others(function: str, metric: str,
                                                       error: Exception) -> None:
    snapshot = fake_collect(FakePsutil(**{function: error}))
    failed = getattr(snapshot, metric)
    assert failed.value is None and not failed.available
    assert type(error).__name__ in failed.error  # type: ignore[operator]
    others = [m for m in ("cpu_utilization", "cpu_logical_count", "memory_total",
                          "memory_available", "memory_utilization", "uptime") if m != metric]
    assert all(getattr(snapshot, m).available for m in others)


class FakePsutilWithoutBootTime(FakePsutil):
    """TEST DOUBLE for a psutil build that lacks boot_time() entirely."""

    def __getattribute__(self, name: str) -> Any:
        if name == "boot_time":
            raise AttributeError(name)
        return super().__getattribute__(name)


def test_missing_psutil_function_is_unsupported() -> None:
    snapshot = fake_collect(FakePsutilWithoutBootTime())
    assert not snapshot.uptime.available and "AttributeError" in snapshot.uptime.error  # type: ignore[operator]
    assert snapshot.cpu_utilization.available


def test_memory_failure_marks_all_memory_metrics_unavailable() -> None:
    snapshot = fake_collect(FakePsutil(virtual_memory=psutil.AccessDenied()))
    for metric in (snapshot.memory_total, snapshot.memory_available, snapshot.memory_utilization):
        assert metric.value is None and "AccessDenied" in metric.error  # type: ignore[operator]
    assert snapshot.memory_total.unit == "bytes" and snapshot.memory_utilization.unit == "percent"
    assert snapshot.cpu_utilization.available and snapshot.uptime.available


def test_value_the_os_cannot_determine_is_unavailable() -> None:
    snapshot = fake_collect(FakePsutil(cpu_count=None))  # psutil's documented "unknown"
    assert snapshot.cpu_logical_count.error == "not reported by the operating system"


@pytest.mark.parametrize(("overrides", "metric"), [
    ({"cpu_percent": 100.1}, "cpu_utilization"),
    ({"cpu_percent": -0.1}, "cpu_utilization"),
    ({"cpu_percent": math.nan}, "cpu_utilization"),
    ({"cpu_percent": True}, "cpu_utilization"),
    ({"cpu_count": 0}, "cpu_logical_count"),
    ({"cpu_count": 2.0}, "cpu_logical_count"),
    ({"virtual_memory": FakeMemory(total=0)}, "memory_total"),
    ({"virtual_memory": FakeMemory(available=-1)}, "memory_available"),
    ({"virtual_memory": FakeMemory(available=17 * GIB)}, "memory_available"),
    ({"virtual_memory": FakeMemory(percent=math.inf)}, "memory_utilization"),
    ({"boot_time": time.time() + 3600}, "uptime"),  # boot time in the future
])
def test_implausible_values_are_rejected_not_clamped(overrides: dict[str, Any], metric: str) -> None:
    result = getattr(fake_collect(FakePsutil(**overrides)), metric)
    assert result.value is None
    assert result.error.startswith("implausible value rejected")  # type: ignore[union-attr]


def test_boundary_values_are_accepted() -> None:
    snapshot = fake_collect(FakePsutil(cpu_percent=100.0, virtual_memory=FakeMemory(
        available=16 * GIB, percent=0.0)))
    assert snapshot.cpu_utilization.value == 100.0
    assert snapshot.memory_available.value == 16 * GIB and snapshot.memory_utilization.value == 0.0


@pytest.mark.parametrize("seconds", [0, 0.05, MIN_CPU_SAMPLE_S - 1e-9, MAX_CPU_SAMPLE_S + 0.1,
                                     math.nan, math.inf, -1])
def test_invalid_cpu_sample_window_is_rejected(seconds: float) -> None:
    ps = FakePsutil()
    with pytest.raises(ValueError, match="cpu_sample_s"):
        fake_collect(ps, cpu_sample_s=seconds)
    assert ps.cpu_intervals == []  # rejected before sampling


# ---------- device identifier ----------

FIXTURE_RAW_ID = "00000000-TEST-FIXTURE-0000-000000000000"


def test_device_id_is_a_stable_one_way_pseudonym() -> None:
    derived = derive_device_id(FIXTURE_RAW_ID)
    assert len(derived) == 32 and int(derived, 16) >= 0
    assert derive_device_id(f"  {FIXTURE_RAW_ID.upper()}\n") == derived  # normalized
    assert derive_device_id(FIXTURE_RAW_ID.replace("0", "1", 1)) != derived
    assert FIXTURE_RAW_ID.lower().replace("-", "") not in derived


def test_unavailable_device_id_is_reported_not_invented() -> None:
    snapshot = fake_collect(FakePsutil(), device=lambda: DeviceId(None, "no machine identifier"))
    assert snapshot.device_id is None and snapshot.device_id_error == "no machine identifier"
    assert snapshot.cpu_utilization.available


def test_identifier_read_failure_is_safe(monkeypatch: pytest.MonkeyPatch) -> None:
    def failing_run(*args: Any, **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd="ioreg", timeout=5)

    monkeypatch.setattr(device_module.sys, "platform", "darwin")
    monkeypatch.setattr(device_module.subprocess, "run", failing_run)
    device_id.cache_clear()
    try:
        result = device_id()
    finally:
        device_id.cache_clear()
    assert result == DeviceId(None, "machine identifier could not be read (TimeoutExpired)")


# ---------- real hardware ----------


def test_real_snapshot_from_this_machine() -> None:
    started = datetime.now(timezone.utc)
    t0 = time.perf_counter()
    snapshot = collect(0.2)
    elapsed = time.perf_counter() - t0

    assert elapsed >= 0.2  # the CPU window really elapsed
    assert started <= snapshot.collected_at <= datetime.now(timezone.utc)
    for name in ("cpu_utilization", "cpu_logical_count", "memory_total", "memory_available",
                 "memory_utilization", "uptime"):
        assert getattr(snapshot, name).available, (name, getattr(snapshot, name).error)
    assert 0 <= snapshot.cpu_utilization.value <= 100  # type: ignore[operator]
    assert snapshot.cpu_logical_count.value == os.cpu_count()
    assert 0 < snapshot.memory_available.value <= snapshot.memory_total.value  # type: ignore[operator]
    # psutil reports utilization from the same reading as total and available.
    total, available = snapshot.memory_total.value, snapshot.memory_available.value
    assert snapshot.memory_utilization.value == pytest.approx(
        (total - available) / total * 100, abs=0.1)  # type: ignore[operator]
    assert snapshot.uptime.value > 0  # type: ignore[operator]
    assert timedelta(seconds=snapshot.uptime.value) < timedelta(days=3650)  # type: ignore[arg-type]


def test_real_memory_and_cpu_count_match_the_cpp_engine() -> None:
    # Independent source: the C++ collector reads sysctl/uname directly.
    try:
        report = run_system_info()
    except ExecutableNotFoundError:
        if os.environ.get("AETHER_REQUIRE_INTEGRATION") == "1":
            raise
        pytest.skip("C++ engine not built")
    snapshot = collect(0.1)
    if report.system.memory_bytes is not None:
        assert snapshot.memory_total.value == report.system.memory_bytes
    if report.system.logical_cpus is not None:
        assert snapshot.cpu_logical_count.value == report.system.logical_cpus


@pytest.mark.skipif(sys.platform != "darwin", reason="IOPlatformUUID is macOS-only")
def test_real_device_id_is_stable_and_hides_the_hardware_uuid() -> None:
    device_id.cache_clear()
    first = device_id()
    device_id.cache_clear()
    second = device_id()
    assert first == second and first.value is not None and len(first.value) == 32

    raw = device_module._raw_identifier()
    assert raw is not None
    snapshot_json = json.dumps(collect(0.1).to_dict())
    for form in (raw, raw.lower(), raw.replace("-", ""), raw.lower().replace("-", "")):
        assert form not in snapshot_json and form not in repr(first)


def test_cli_prints_a_real_json_snapshot(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main(["--json", "--cpu-sample", "0.1"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == SCHEMA_ID and data["cpu_sample_s"] == 0.1
    assert data["memory_total"]["available"] is True


def test_cli_rejects_an_invalid_window(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli_main(["--cpu-sample", "10"])
    assert exit_info.value.code == 2 and "cpu_sample_s" in capsys.readouterr().err
