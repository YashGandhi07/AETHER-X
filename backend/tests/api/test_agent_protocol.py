"""The authenticated agent protocol: heartbeats with capability reports,
replay and freshness checks, rate and size limits, status transitions and
the stop message.

Commits to the PostgreSQL TEST database (rows deleted before each test).
Devices and their hardware reports are SYNTHETIC TEST FIXTURES sent by a
TEST DOUBLE agent (account_support.FakeAgent) on the server's fake clock.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select

from aether_api.database import Database
from aether_api.db_models import AuditEvent, Device

from .account_support import Env, FakeAgent, login, make_env, owner_headers, pair_device


@pytest.fixture
def env(clean_test_db: Database) -> Env:
    return make_env(clean_test_db)


@pytest.fixture
def paired(env: Env) -> tuple[Any, str, FakeAgent]:
    owner = env.client()
    csrf = login(owner)
    return owner, csrf, pair_device(env, owner, csrf)


def _device(owner: Any, agent: FakeAgent) -> dict[str, Any]:
    return owner.get(f"/api/v1/devices/{agent.device_id}").json()  # type: ignore[no-any-return]


def test_heartbeat_records_the_reported_hardware_and_capabilities(env: Env, paired: Any) -> None:
    owner, _, agent = paired
    response = agent.heartbeat(uptime_s=120.5, cpu_utilization_percent=12.5, memory_utilization_percent=40.0)
    assert response.status_code == 200 and response.json()["status"] == "online"
    reported = _device(owner, agent)["last_reported"]
    assert reported["hardware"] == {"os_family": "linux", "os_version": "TEST_FIXTURE 1.0", "architecture": "fixture64",
                                    "cpu_model": "TEST_FIXTURE CPU", "cpu_logical_count": 4,
                                    "cpu_physical_count": None, "memory_total_bytes": 8 * 1024 ** 3}
    assert reported["capabilities"] == ["heartbeat", "telemetry.cpu"]
    assert reported["cpu_utilization_percent"] == 12.5 and reported["interval_s"] == 30
    assert "seq" not in reported and "sent_at_utc" not in reported   # protocol fields are not "state"


GPU = {"vendor": "nvidia", "name": "TEST_FIXTURE GPU", "memory_total_bytes": 8 * 1024 ** 3,
       "memory_free_bytes": 6 * 1024 ** 3, "utilization_percent": 12.0, "temperature_c": 45.0, "power_draw_w": 30.5}
WITH_GPU = ["heartbeat", "telemetry.cpu", "telemetry.gpu"]


def test_heartbeat_records_gpu_readings_and_omits_what_was_not_reported(env: Env, paired: Any) -> None:
    owner, _, agent = paired
    partial = {"vendor": "nvidia", "name": "TEST_FIXTURE laptop GPU", "memory_total_bytes": 4 * 1024 ** 3}
    assert agent.heartbeat(gpus=[GPU, partial], capabilities=WITH_GPU).status_code == 200
    reported = _device(owner, agent)["last_reported"]
    assert reported["gpus"][0] == GPU
    assert reported["gpus"][1] == {**partial, "memory_free_bytes": None, "utilization_percent": None,
                                   "temperature_c": None, "power_draw_w": None}
    assert "telemetry.gpu" in reported["capabilities"]


@pytest.mark.parametrize("change", [
    {"capabilities": WITH_GPU},                                         # claims GPU telemetry without readings
    {"gpus": [GPU]},                                                    # readings without the capability
    {"gpus": [], "capabilities": WITH_GPU},
    {"gpus": [GPU] * 9, "capabilities": WITH_GPU},
    {"gpus": [{**GPU, "vendor": "amd"}], "capabilities": WITH_GPU},
    {"gpus": [{**GPU, "memory_free_bytes": 9 * 1024 ** 3}], "capabilities": WITH_GPU},   # more free than total
    {"gpus": [{**GPU, "temperature_c": 500}], "capabilities": WITH_GPU},
    {"gpus": [{**GPU, "utilization_percent": -1}], "capabilities": WITH_GPU},
    {"gpus": [{**GPU, "name": "evil\nlog line"}], "capabilities": WITH_GPU},
    {"gpus": [{**GPU, "fan_speed": 50}], "capabilities": WITH_GPU},    # fields we do not accept
])
def test_malformed_gpu_reports_are_refused(env: Env, paired: Any, change: dict[str, Any]) -> None:
    owner, _, agent = paired
    assert agent.heartbeat(**change).status_code == 422
    assert _device(owner, agent)["last_reported"] is None


def test_status_moves_through_online_stale_offline_and_stopped(env: Env, paired: Any) -> None:
    owner, _, agent = paired
    fresh = _device(owner, agent)
    assert (fresh["status"], fresh["connectivity"]["reason"]) == ("offline", "never_connected")
    agent.heartbeat()
    assert _device(owner, agent)["status"] == "online"
    env.clock.advance(seconds=91)
    assert _device(owner, agent)["status"] == "stale"
    env.clock.advance(seconds=510)
    assert (_device(owner, agent)["status"], _device(owner, agent)["connectivity"]["reason"]) == \
        ("offline", "no_recent_contact")
    agent.heartbeat()
    assert _device(owner, agent)["status"] == "online"
    env.clock.advance(seconds=5)
    stopped = agent.goodbye()
    assert stopped.status_code == 200 and stopped.json()["status"] == "offline"
    assert stopped.json()["connectivity"]["reason"] == "agent_stopped"
    env.clock.advance(seconds=30)
    assert agent.heartbeat().json()["status"] == "online"          # a restarted agent is online again
    with env.db.session() as session:
        assert session.scalars(select(AuditEvent.event).where(AuditEvent.event == "device.agent_stopped")).all() \
            == ["device.agent_stopped"]


def test_replayed_and_reordered_messages_are_refused(env: Env, paired: Any) -> None:
    owner, _, agent = paired
    assert agent.heartbeat(seq=100, uptime_s=1.0).status_code == 200
    env.clock.advance(seconds=30)
    for seq in (100, 99, 1):
        response = agent.heartbeat(seq=seq, uptime_s=999.0)
        assert response.status_code == 409 and response.json()["error"]["code"] == "message_replayed"
        assert agent.goodbye(seq=seq).status_code == 409
    assert _device(owner, agent)["last_reported"]["uptime_s"] == 1.0   # nothing from the refused messages
    assert agent.heartbeat(seq=101).status_code == 200


@pytest.mark.parametrize("offset", [timedelta(seconds=-121), timedelta(seconds=121), timedelta(days=-1)])
def test_messages_dated_far_from_the_server_clock_are_refused(env: Env, paired: Any, offset: timedelta) -> None:
    owner, _, agent = paired
    response = agent.heartbeat(sent_at_utc=(env.clock.now + offset).isoformat())
    assert response.status_code == 400 and response.json()["error"]["code"] == "message_expired"
    assert _device(owner, agent)["connectivity"]["last_verified_contact_utc"] is None


def test_heartbeats_are_rate_limited(env: Env, paired: Any) -> None:
    _, _, agent = paired
    assert agent.heartbeat().status_code == 200
    env.clock.advance(seconds=4)
    limited = agent.heartbeat()
    assert limited.status_code == 429 and limited.json()["error"]["code"] == "heartbeat_too_frequent"
    assert limited.headers["retry-after"] == "6"
    env.clock.advance(seconds=6)
    assert agent.heartbeat().status_code == 200


def test_reported_os_must_match_the_paired_platform(env: Env, paired: Any) -> None:
    owner, _, agent = paired
    agent.platform = "windows"
    response = agent.heartbeat()
    assert response.status_code == 422 and response.json()["error"]["code"] == "platform_mismatch"
    assert _device(owner, agent)["last_reported"] is None


@pytest.mark.parametrize("change", [
    {"capabilities": ["gpu.nvidia"]},                                   # not a capability we can claim
    {"capabilities": ["heartbeat", "heartbeat"]},
    {"hardware": {"os_family": "linux", "os_version": "1", "architecture": "x", "gpu": "RTX"}},  # GPUs go in "gpus"
    {"hardware": {"os_family": "linux", "os_version": "1", "architecture": "bad arch!"}},
    {"hardware": {"os_family": "linux", "os_version": "x" * 65, "architecture": "x"}},
    {"hardware": {"os_family": "linux", "os_version": "evil\nlog line", "architecture": "x"}},
    {"hardware": {"os_family": "linux", "os_version": "1", "architecture": "x", "cpu_logical_count": 0}},
    {"interval_s": 1}, {"interval_s": 3600}, {"cpu_utilization_percent": 101},
    {"seq": 0}, {"seq": "1"}, {"sent_at_utc": "yesterday"}, {"sent_at_utc": "2030-01-01T12:00:00"},  # naive time
    {"command": "rm -rf /"},
])
def test_malformed_heartbeats_are_refused(env: Env, paired: Any, change: dict[str, Any]) -> None:
    owner, _, agent = paired
    response = agent.heartbeat(**change)
    assert response.status_code == 422, response.text
    assert _device(owner, agent)["last_reported"] is None


def test_oversized_requests_are_refused_before_parsing(env: Env, paired: Any) -> None:
    _, _, agent = paired
    response = agent.client.post("/api/v1/devices/self/heartbeat", headers={**agent.auth, "Content-Type": "application/json"},
                                 content=b"{" + b" " * 70_000 + b"}")
    assert response.status_code == 413 and response.json()["error"]["code"] == "request_too_large"


def test_revoked_device_can_no_longer_talk(env: Env, paired: Any) -> None:
    owner, csrf, agent = paired
    agent.heartbeat()
    owner.post(f"/api/v1/devices/{agent.device_id}/revoke", headers=owner_headers(csrf))
    env.clock.advance(seconds=30)
    for response in (agent.heartbeat(), agent.goodbye(), agent.take()):
        assert response.status_code == 401
    with env.db.session() as session:
        device = session.get(Device, agent.device_id)
        assert device is not None and device.credential_digest is None and device.state == "revoked"


def test_a_pending_device_cannot_report(env: Env) -> None:
    owner = env.client()
    csrf = login(owner)
    created = owner.post("/api/v1/devices/pairings", headers=owner_headers(csrf),
                         json={"name": "TEST_FIXTURE pending", "platform": "linux"}).json()
    agent = env.agent()
    agent.claim(created["pairing_code"])
    response = agent.heartbeat()
    assert response.status_code == 403 and response.json()["error"]["code"] == "device_not_approved"
