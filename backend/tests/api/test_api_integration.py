"""Integration: the real API backed by the real C++ engine.

Skipped when the C++ engine is not built; AETHER_REQUIRE_INTEGRATION=1 makes
that a failure instead. The benchmark test saves into the PostgreSQL TEST
database (never the development one) and is skipped when that is unreachable.
"""

from __future__ import annotations

import os
import platform

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from aether_api.config import Settings
from aether_api.database import Database
from aether_api.db_models import BenchmarkRun, Experiment, RunStatus, TimingSample
from aether_api.main import create_app
from aether_bench import ExecutableNotFoundError, resolve_executable

from .local_token_support import operator_client


def _engine_built() -> bool:
    try:
        resolve_executable("system_info")
        resolve_executable("run_benchmark")
        return True
    except ExecutableNotFoundError:
        return False


pytestmark = pytest.mark.skipif(
    not _engine_built() and os.environ.get("AETHER_REQUIRE_INTEGRATION") != "1",
    reason="C++ engine not built (cmake -S cpp -B cpp/build && cmake --build cpp/build)")


def test_real_health_and_system() -> None:
    with TestClient(create_app(Settings()), client=("127.0.0.1", 50000)) as client:
        health = client.get("/api/v1/health").json()
        assert health["status"] == "ok" and health["engine_available"] is True

        response = client.get("/api/v1/system")
        assert response.status_code == 200
        host = response.json()["host"]

    # Cross-check against Python's independent view of this machine.
    assert host["logical_cpus"] == os.cpu_count()
    machine = platform.machine().lower()
    assert host["architecture"] == {"amd64": "x86_64", "aarch64": "arm64"}.get(machine, machine)
    if platform.system() == "Darwin":
        assert host["os_family"] == "macOS"
        assert host["os_version"] == platform.mac_ver()[0]
        assert host["cpu_model"]  # detected, non-empty


def test_real_benchmark_is_saved_exactly_and_retrievable(clean_test_db: Database) -> None:
    """Runs the real C++ engine over HTTP (small, fast workload), then checks
    the stored rows and the GET response against the POST response."""
    request = {"workload": "vector_add_parallel", "size": 65536, "threads": 2,
               "warmup_runs": 1, "measured_runs": 5}
    with operator_client(create_app(Settings(), database=clean_test_db)) as client:
        response = client.post("/api/v1/benchmarks/run", json=request)
        assert response.status_code == 200, response.text
        body = response.json()
        experiment_id = body["result"]["experiment_id"]
        fetched = client.get(f"/api/v1/benchmarks/{experiment_id}")
        history = client.get("/api/v1/benchmarks").json()

    assert body["status"] == "succeeded" and body["request"] == request
    result = body["result"]
    assert result["workload"] == "vector_add_parallel" and result["input_size"] == 65536
    assert 1 <= result["thread_count"] <= 2
    assert len(result["samples_ms"]) == 5 and all(s > 0 for s in result["samples_ms"])
    assert result["warmup_runs_executed"] >= 1
    assert body["host"]["logical_cpus"] == os.cpu_count()  # measured on this machine
    # Linux's engine fallback reports no CPU model (null); a fixture's model must never appear.
    assert not (body["host"]["cpu_model"] or "").startswith("TEST_FIXTURE")

    with clean_test_db.session() as session:
        experiment = session.get(Experiment, uuid.UUID(experiment_id))
        assert experiment is not None
        assert experiment.run.status is RunStatus.SUCCEEDED
        assert str(experiment.run.engine_run_id) == body["run_id"]
        stored = session.scalars(select(TimingSample.duration_ms)
                                 .where(TimingSample.experiment_id == experiment.id)
                                 .order_by(TimingSample.sample_index)).all()
        assert session.scalar(select(func.count()).select_from(BenchmarkRun)) == 1
    # Bit-for-bit: the samples in PostgreSQL are the values the engine reported.
    assert [v.hex() for v in stored] == [v.hex() for v in result["samples_ms"]]
    assert experiment.median_ms == result["statistics"]["median"]

    assert fetched.status_code == 200 and fetched.json() == body
    assert history["total"] == 1 and history["items"][0]["experiment_id"] == experiment_id
