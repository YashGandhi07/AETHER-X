"""Shared API test fixtures.

The metadata provider is replaced with SYNTHETIC data labelled TEST_FIXTURE,
so unit tests are deterministic and never mistaken for real hardware readings.
Only test_api_integration.py talks to the real C++ collector.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from datetime import datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from aether_api.benchmarks import BenchmarkService
from aether_api.config import Settings
from aether_api.db_models import RunStatus
from aether_api.main import create_app
from aether_api.models import BenchmarkRunRequest
from aether_api.system_info import SystemInfoProvider
from aether_bench import (
    MATRIX_WORKLOADS,
    BenchmarkSpec,
    BuildInfo,
    CoreType,
    ProfileRun,
    SystemInfo,
    SystemReport,
    parse_report,
)

from ..fixtures import synthetic_record, synthetic_report
from .local_token_support import operator_client


def synthetic_system_report() -> SystemReport:
    return SystemReport(
        schema="aether.system_info.v1",
        generated_at_utc="2000-01-01T00:00:00Z",
        system=SystemInfo(
            os_family="TEST_FIXTURE_os",
            os_version=None,  # exercises the null path
            os_build="TEST_FIXTURE_build",
            kernel_release=None,
            architecture="TEST_FIXTURE_arch",
            process_translated=False,
            cpu_model="TEST_FIXTURE CPU (not a real reading)",
            logical_cpus=2,
            physical_cpus=2,
            core_types=(CoreType(name="TEST_FIXTURE_core", physical_cpus=2),),
            cache_line_bytes=None,
            memory_bytes=1024,
        ),
        build=BuildInfo(
            compiler_id="TEST_FIXTURE_compiler",
            compiler_version="0.0.0",
            cxx_standard="C++20",
            build_type="Release",
            cmake_cxx_flags=None,
            assertions_enabled=False,
        ),
    )


class CountingFetch:
    """A fetch function that records calls and can be told to fail."""

    def __init__(self, result: Callable[[], SystemReport] = synthetic_system_report) -> None:
        self.calls = 0
        self.result = result

    def __call__(self) -> SystemReport:
        self.calls += 1
        return self.result()


class FakeBenchmarkRun:
    """Stands in for aether_bench.run_benchmark: records the spec it receives
    and returns a SYNTHETIC one-record report shaped like that spec."""

    def __init__(self) -> None:
        self.specs: list[BenchmarkSpec] = []
        self.error: Exception | None = None

    def __call__(self, spec: BenchmarkSpec) -> ProfileRun:
        self.specs.append(spec)
        if self.error is not None:
            raise self.error
        document = synthetic_report()
        record = synthetic_record("00000000-0000-4000-8000-000000000001",
                                  [float(i + 1) for i in range(spec.measured_runs)])
        record.update(workload=spec.workload, thread_count=spec.threads,
                      input_size=spec.size * spec.size if spec.workload in MATRIX_WORKLOADS else spec.size)
        record["config"]["warmup_runs"] = spec.warmup_runs
        record["warmup_runs_executed"] = max(spec.warmup_runs, 1)
        document["results"] = [record]
        return ProfileRun(report=parse_report(json.dumps(document)), stdout="", stderr="",
                          wall_time_s=0.25)


class RecordingStore:
    """TEST DOUBLE for persistence.BenchmarkStore: keeps what the service
    would save in memory (no database) and can be told to fail."""

    def __init__(self) -> None:
        self.succeeded: list[tuple[BenchmarkRunRequest, ProfileRun, datetime, datetime]] = []
        self.failed: list[dict[str, Any]] = []
        self.error: Exception | None = None

    def save_succeeded(self, request: BenchmarkRunRequest, run: ProfileRun,
                       started_at: datetime, finished_at: datetime) -> None:
        if self.error is not None:
            raise self.error
        self.succeeded.append((request, run, started_at, finished_at))

    def save_failed(self, request: BenchmarkRunRequest, status: RunStatus, error_code: str,
                    error_message: str, started_at: datetime, finished_at: datetime) -> None:
        if self.error is not None:
            raise self.error
        self.failed.append(dict(request=request, status=status, error_code=error_code,
                                error_message=error_message))


@pytest.fixture
def store() -> RecordingStore:
    return RecordingStore()


@pytest.fixture
def fetch() -> CountingFetch:
    return CountingFetch()


@pytest.fixture
def fake_run() -> FakeBenchmarkRun:
    return FakeBenchmarkRun()


@pytest.fixture
def local_client(settings: Settings, fetch: CountingFetch, fake_run: FakeBenchmarkRun,
                 store: RecordingStore) -> Iterator[TestClient]:
    """A client whose requests come from 127.0.0.1, like a local developer."""
    app = create_app(settings, SystemInfoProvider(fetch), BenchmarkService(fake_run, store))  # type: ignore[arg-type]
    with operator_client(app, raise_server_exceptions=False) as test_client:
        yield test_client


@pytest.fixture
def settings() -> Settings:
    return Settings(log_level="DEBUG")


@pytest.fixture
def client(settings: Settings, fetch: CountingFetch, fake_run: FakeBenchmarkRun,
           store: RecordingStore) -> Iterator[TestClient]:
    """Default TestClient: its client host is 'testclient', i.e. NOT loopback."""
    app = create_app(settings, SystemInfoProvider(fetch), BenchmarkService(fake_run, store))  # type: ignore[arg-type]
    with operator_client(app, "testclient", raise_server_exceptions=False) as test_client:
        yield test_client
