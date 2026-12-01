"""Security invariants of the device-agent endpoints that other suites do not
pin down: they serve loopback clients only, sequence numbers have hard bounds,
and the stop message is held to the same freshness and replay rules as a
heartbeat.

Commits to the PostgreSQL TEST database (rows deleted before each test).
Owner, password, devices and credentials are SYNTHETIC TEST FIXTURES; the
device is a TEST DOUBLE agent (account_support.FakeAgent) on the server's
fake clock.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from aether_api.database import Database
from aether_api.db_models import AuditEvent, Device, DevicePairing

from .account_support import DASHBOARD, Env, FakeAgent, login, make_env, owner_headers, pair_device

# Private, link-local, public, IPv6 and IPv4-mapped addresses: none is loopback.
REMOTE_CLIENTS = ["192.168.2.19", "10.0.0.7", "172.16.0.1", "169.254.1.1", "8.8.8.8", "fe80::1",
                  "2001:db8::1", "::ffff:192.168.2.19"]


@pytest.fixture
def env(clean_test_db: Database) -> Env:
    return make_env(clean_test_db)


@pytest.fixture
def paired(env: Env) -> tuple[Any, str, FakeAgent]:
    owner = env.client()
    csrf = login(owner)
    return owner, csrf, pair_device(env, owner, csrf)


def _remote(env: Env, host: str, agent: FakeAgent) -> FakeAgent:
    """The same credential and clock, presented from another address."""
    remote = FakeAgent(TestClient(env.app, raise_server_exceptions=False, client=(host, 50000)), env.clock,
                       agent.platform)
    remote.credential, remote.device_id, remote.seq = agent.credential, agent.device_id, agent.seq
    return remote


# ---------- loopback only ----------


@pytest.mark.parametrize("host", REMOTE_CLIENTS)
def test_device_endpoints_refuse_non_loopback_clients(env: Env, paired: Any, host: str) -> None:
    owner, _, agent = paired
    agent.heartbeat()
    env.clock.advance(seconds=30)
    remote = _remote(env, host, agent)
    for response in (remote.heartbeat(), remote.goodbye(), remote.take()):
        assert response.status_code == 403 and response.json()["error"]["code"] == "local_only"
    # Nothing a remote message carried was recorded.
    device = owner.get(f"/api/v1/devices/{agent.device_id}").json()
    assert device["status"] == "online" and device["connectivity"]["reason"] is None
    with env.db.session() as session:
        assert session.get(Device, agent.device_id).last_heartbeat_seq == agent.seq  # type: ignore[union-attr]


@pytest.mark.parametrize("host", REMOTE_CLIENTS)
def test_pairing_claims_from_non_loopback_clients_are_refused(env: Env, host: str) -> None:
    owner = env.client()
    csrf = login(owner)
    created = owner.post("/api/v1/devices/pairings", headers=owner_headers(csrf),
                         json={"name": "TEST_FIXTURE remote", "platform": "linux"}).json()
    remote = FakeAgent(TestClient(env.app, raise_server_exceptions=False, client=(host, 50000)), env.clock)
    response = remote.claim(created["pairing_code"])
    assert response.status_code == 403 and response.json()["error"]["code"] == "local_only"
    assert remote.credential is None
    # The code was not consumed: a local agent can still use it.
    with env.db.session() as session:
        assert session.scalar(select(DevicePairing.state)) == "awaiting_device"
        assert session.scalar(select(func.count()).select_from(Device)) == 0
    assert env.agent().claim(created["pairing_code"]).status_code == 201


# ---------- sequence numbers ----------


@pytest.mark.parametrize("seq", [0, -1, 2 ** 62 + 1, 2 ** 63, 1.5, "7", True])
def test_out_of_range_sequence_numbers_are_refused(env: Env, paired: Any, seq: Any) -> None:
    owner, _, agent = paired
    for response in (agent.heartbeat(seq=seq), agent.goodbye(seq=seq)):
        assert response.status_code == 422, response.text
    assert owner.get(f"/api/v1/devices/{agent.device_id}").json()["last_reported"] is None


def test_missing_or_null_sequence_numbers_are_refused(env: Env, paired: Any) -> None:
    owner, _, agent = paired
    when = env.clock.now.isoformat()
    for body in ({"sent_at_utc": when}, {"seq": None, "sent_at_utc": when}):
        response = agent.client.post("/api/v1/devices/self/goodbye", headers=agent.auth, json=body)
        assert response.status_code == 422, response.text
    assert owner.get(f"/api/v1/devices/{agent.device_id}").json()["connectivity"]["agent_stopped_at_utc"] is None


def test_the_largest_sequence_number_is_accepted_once_and_then_nothing_more(env: Env, paired: Any) -> None:
    _, _, agent = paired
    assert agent.heartbeat(seq=2 ** 62).status_code == 200
    env.clock.advance(seconds=30)
    assert agent.heartbeat(seq=2 ** 62).status_code == 409           # replay of the maximum
    assert agent.goodbye(seq=2 ** 62).status_code == 409


def test_heartbeat_and_goodbye_share_one_sequence(env: Env, paired: Any) -> None:
    owner, _, agent = paired
    assert agent.heartbeat(seq=10).status_code == 200
    assert agent.goodbye(seq=11).status_code == 200
    env.clock.advance(seconds=30)
    for seq in (10, 11):                                              # neither number can be reused
        assert agent.heartbeat(seq=seq).status_code == 409
    assert agent.heartbeat(seq=12).status_code == 200
    assert owner.get(f"/api/v1/devices/{agent.device_id}").json()["status"] == "online"


# ---------- the stop message ----------


@pytest.mark.parametrize("offset", [timedelta(seconds=-121), timedelta(seconds=121), timedelta(hours=-6)])
def test_expired_or_future_goodbyes_change_nothing(env: Env, paired: Any, offset: timedelta) -> None:
    owner, _, agent = paired
    agent.heartbeat()
    stale = (env.clock.now + offset).isoformat()
    response = agent.client.post("/api/v1/devices/self/goodbye", headers=agent.auth,
                                 json={"seq": agent.next_seq(), "sent_at_utc": stale})
    assert response.status_code == 400 and response.json()["error"]["code"] == "message_expired"
    device = owner.get(f"/api/v1/devices/{agent.device_id}").json()
    assert device["status"] == "online" and device["connectivity"]["agent_stopped_at_utc"] is None
    with env.db.session() as session:
        assert session.scalars(select(AuditEvent).where(AuditEvent.event == "device.agent_stopped")).all() == []


def test_goodbye_is_refused_from_browsers_and_without_a_credential(env: Env, paired: Any) -> None:
    _, _, agent = paired
    body = {"seq": agent.next_seq(), "sent_at_utc": env.clock.now.isoformat()}
    from_page = agent.client.post("/api/v1/devices/self/goodbye", json=body,
                                  headers={**agent.auth, "Origin": DASHBOARD})
    assert from_page.status_code == 403 and from_page.json()["error"]["code"] == "browser_not_allowed"
    assert agent.client.post("/api/v1/devices/self/goodbye", json=body).status_code == 401
    forged = agent.client.post("/api/v1/devices/self/goodbye", json=body,
                               headers={"Authorization": "Bearer aetherdev_" + "F" * 43})
    assert forged.status_code == 401


def test_goodbye_of_one_device_cannot_stop_another(env: Env, paired: Any) -> None:
    owner, csrf, first = paired
    second = pair_device(env, owner, csrf, name="TEST_FIXTURE second")
    first.heartbeat()
    second.heartbeat()
    assert second.goodbye().status_code == 200
    statuses = {d["name"]: (d["status"], d["connectivity"]["reason"])
                for d in owner.get("/api/v1/devices").json()["items"]}
    assert statuses["TEST_FIXTURE laptop"] == ("online", None)
    assert statuses["TEST_FIXTURE second"] == ("offline", "agent_stopped")
