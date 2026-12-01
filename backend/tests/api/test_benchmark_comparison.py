"""GET /api/v1/benchmarks/compare against the test database. Experiments are
saved from SYNTHETIC engine reports; nothing here is a measurement."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from aether_api.config import Settings
from aether_api.database import Database
from aether_api.main import create_app
from aether_api.models import BenchmarkRunRequest
from aether_api.persistence import BenchmarkStore

from ..fixtures import synthetic_profile_run

URL = "/api/v1/benchmarks/compare"
SLOW = [10.0, 10.2, 10.1, 10.3, 9.9, 10.4, 10.05, 10.25]
FAST = [8.0, 8.1, 7.9, 8.2, 8.05, 8.3, 7.8, 8.15]
NOW = datetime(2000, 1, 1, tzinfo=timezone.utc)


@pytest.fixture
def store(clean_test_db: Database) -> BenchmarkStore:
    return BenchmarkStore(clean_test_db)


def _client(database: Database, store: BenchmarkStore, host: str = "127.0.0.1") -> TestClient:
    app = create_app(Settings(log_level="DEBUG"), database=database, benchmark_store=store)
    return TestClient(app, raise_server_exceptions=False, client=(host, 50000))


@pytest.fixture
def client(clean_test_db: Database, store: BenchmarkStore) -> Iterator[TestClient]:
    with _client(clean_test_db, store) as test_client:
        yield test_client


def _save(store: BenchmarkStore, samples: list[float], **kwargs: object) -> str:
    request = BenchmarkRunRequest(workload="vector_add", size=4096)
    return str(store.save_succeeded(request, synthetic_profile_run(samples, **kwargs), NOW, NOW))  # type: ignore[arg-type]


def test_compares_two_saved_experiments_from_their_samples(client: TestClient, store: BenchmarkStore) -> None:
    baseline, candidate = _save(store, SLOW), _save(store, FAST)
    response = client.get(URL, params={"baseline": baseline, "candidate": candidate})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["comparable"] and body["incompatibilities"] == [] and body["time_unit"] == "ms"
    assert body["baseline"]["experiment_id"] == baseline and body["baseline"]["samples_ms"] == SLOW
    assert body["candidate"]["samples_ms"] == FAST
    result = body["result"]
    assert result["verdict"] == "faster" and result["test"]["method"] == "mann_whitney_exact"
    assert result["test"]["p_value"] < 0.05 and result["test"]["alpha"] == 0.05
    assert result["speedup"] == pytest.approx(10.15 / 8.075)


def test_unlike_experiments_get_reasons_instead_of_a_result(client: TestClient, store: BenchmarkStore) -> None:
    baseline, candidate = _save(store, SLOW), _save(store, FAST, input_size=8192)
    body = client.get(URL, params={"baseline": baseline, "candidate": candidate}).json()
    assert body["comparable"] is False and body["result"] is None
    assert "Different input sizes" in body["incompatibilities"][0]


def test_unknown_experiments_are_404(client: TestClient, store: BenchmarkStore) -> None:
    known = _save(store, SLOW)
    for params in ({"baseline": known, "candidate": str(uuid.uuid4())},
                   {"baseline": str(uuid.uuid4()), "candidate": known}):
        response = client.get(URL, params=params)
        assert response.status_code == 404


@pytest.mark.parametrize("params", [
    {}, {"baseline": "not-a-uuid", "candidate": "also-not"},
    {"baseline": "00000000-0000-4000-8000-000000000001"},
])
def test_invalid_parameters_are_422(client: TestClient, params: dict[str, str]) -> None:
    assert client.get(URL, params=params).status_code == 422


def test_comparison_is_read_only_and_local_only(clean_test_db: Database, store: BenchmarkStore) -> None:
    baseline, candidate = _save(store, SLOW), _save(store, FAST)
    params = {"baseline": baseline, "candidate": candidate}
    with _client(clean_test_db, store, host="192.168.2.19") as remote:
        assert remote.get(URL, params=params).status_code == 403
    with _client(clean_test_db, store) as local:
        assert local.post(URL, params=params).status_code == 405
        before = store.history(limit=10, offset=0)
        local.get(URL, params=params)
        assert store.history(limit=10, offset=0) == before
