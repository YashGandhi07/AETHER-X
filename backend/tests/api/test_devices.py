"""Device pairing, credentials, status and revocation.

Commits to the PostgreSQL TEST database (rows deleted before each test).
Devices are SYNTHETIC TEST FIXTURES created through a TEST DOUBLE agent
(account_support.FakeAgent); no real machine is paired or contacted.
"""

from __future__ import annotations

import threading
import time
import uuid
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from aether_api.database import Database
from aether_api.db_models import AuditEvent, Device, DevicePairing
import aether_api.devices as devices_module
from aether_api.devices import MAX_OPEN_PAIRINGS

from .account_support import DASHBOARD, Env, FakeAgent, login, make_env, owner_headers, pair_device

PAIRINGS = "/api/v1/devices/pairings"


@pytest.fixture
def env(clean_test_db: Database) -> Env:
    return make_env(clean_test_db)


@pytest.fixture
def owner(env: Env) -> tuple[Any, str]:
    client = env.client()
    return client, login(client)


def _start(owner: tuple[Any, str], name: str = "TEST_FIXTURE desktop", platform: str = "linux") -> dict[str, Any]:
    client, csrf = owner
    response = client.post(PAIRINGS, headers=owner_headers(csrf), json={"name": name, "platform": platform})
    assert response.status_code == 201, response.text
    return response.json()  # type: ignore[no-any-return]


def _approve(owner: tuple[Any, str], pairing_id: str, code: str) -> Any:
    client, csrf = owner
    return client.post(f"{PAIRINGS}/{pairing_id}/approve", headers=owner_headers(csrf),
                       json={"confirmation_code": code})


# ---------- the happy path ----------


def test_pairing_requires_claim_and_explicit_confirmation(env: Env, owner: tuple[Any, str]) -> None:
    client, _ = owner
    assert client.get("/api/v1/devices").json() == {"items": []}   # nothing invented
    started = _start(owner)
    code, pairing = started["pairing_code"], started["pairing"]
    assert pairing["state"] == "awaiting_device" and len(code) == 14 and code.count("-") == 2
    assert code not in client.get(PAIRINGS).text                    # shown once, never again

    agent = env.agent()
    claim = agent.claim(code.lower().replace("-", " "))             # typed loosely: still accepted
    assert claim.status_code == 201
    assert agent.credential is not None and agent.credential.startswith("aetherdev_")
    assert agent.confirmation_code is not None and len(agent.confirmation_code) == 6

    # Not usable before the owner confirms.
    pending = agent.heartbeat()
    assert pending.status_code == 403 and pending.json()["error"]["code"] == "device_not_approved"
    listed = client.get("/api/v1/devices").json()["items"]
    assert [(d["registration"], d["status"]) for d in listed] == [("pending", "pending")]

    wrong = "000000" if agent.confirmation_code != "000000" else "111111"
    mismatch = _approve(owner, pairing["id"], wrong)
    assert mismatch.status_code == 400 and mismatch.json()["error"]["code"] == "confirmation_mismatch"
    assert "4 attempt(s) left" in mismatch.json()["error"]["message"]

    approved = _approve(owner, pairing["id"], agent.confirmation_code)
    assert approved.status_code == 200
    device = approved.json()
    assert device["registration"] == "paired" and device["status"] == "offline"  # paired, not heard from yet
    assert device["connectivity"]["last_verified_contact_utc"] is None

    beat = agent.heartbeat(uptime_s=1234.5, monitoring="active")
    assert beat.status_code == 200 and beat.json()["status"] == "online"
    assert beat.json()["last_reported"]["uptime_s"] == 1234.5
    assert client.get(PAIRINGS).json() == {"items": []}             # finished pairings leave the list


def test_unreachable_device_is_offline_not_powered_off(env: Env, owner: tuple[Any, str]) -> None:
    client, csrf = owner
    agent = pair_device(env, client, csrf)
    agent.heartbeat(monitoring="active", uptime_s=10.0)
    env.clock.advance(seconds=91)
    stale = client.get(f"/api/v1/devices/{agent.device_id}").json()
    assert stale["status"] == "stale" and stale["connectivity"]["reason"] is None
    env.clock.advance(seconds=510)                       # 601 s without contact
    device = client.get(f"/api/v1/devices/{agent.device_id}").json()
    assert device["status"] == "offline"
    assert device["connectivity"]["status"] == "offline"
    assert device["connectivity"]["reason"] == "no_recent_contact"
    assert "power state is unknown" in env.app.openapi()["components"]["schemas"]["ConnectivityModel"][
        "properties"]["status"]["description"]
    # The last report is kept, labelled with its time, and never presented as current.
    assert device["last_reported"]["monitoring"] == "active"
    assert device["last_reported"]["reported_at_utc"] < device["connectivity"]["last_verified_contact_utc"] or \
        device["last_reported"]["reported_at_utc"] == device["connectivity"]["last_verified_contact_utc"]
    assert "power" not in device and "powered_off" not in str(device)


def test_device_ids_are_random_not_hardware_identifiers(env: Env, owner: tuple[Any, str]) -> None:
    client, csrf = owner
    agents = [pair_device(env, client, csrf, name=f"TEST_FIXTURE {i}") for i in range(2)]
    ids = [agent.device_id for agent in agents]
    assert all(isinstance(i, uuid.UUID) and i.version == 4 for i in ids) and ids[0] != ids[1]
    with env.db.session() as session:
        columns = session.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'devices'")).scalars().all()
    assert not {"serial", "mac_address", "hardware_id", "hostname"} & set(columns)


# ---------- replay, expiry, guessing ----------


def test_pairing_code_is_single_use(env: Env, owner: tuple[Any, str]) -> None:
    code = _start(owner)["pairing_code"]
    first, second = env.agent(), env.agent()
    assert first.claim(code).status_code == 201
    replay = second.claim(code)
    assert replay.status_code == 400 and replay.json()["error"]["code"] == "pairing_code_invalid"
    with env.db.session() as session:
        assert session.scalar(select(DevicePairing.state)) == "awaiting_approval"
        assert len(session.scalars(select(Device)).all()) == 1


def test_concurrent_claims_of_one_code_create_one_device(env: Env, owner: tuple[Any, str],
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    code = _start(owner)["pairing_code"]
    # Widen the race: each claim pauses inside its transaction after reading the
    # pairing, so without the row lock every claim would see it unclaimed.
    real = devices_module.security.new_confirmation_code
    monkeypatch.setattr(devices_module.security, "new_confirmation_code",
                        lambda: (time.sleep(0.2), real())[1])
    statuses: list[int] = []
    barrier = threading.Barrier(5)

    def claim() -> None:
        agent = env.agent(("127.0.0.%d" % (len(statuses) + 2), 50000))
        barrier.wait()
        statuses.append(agent.claim(code).status_code)

    threads = [threading.Thread(target=claim) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert sorted(statuses) == [201, 400, 400, 400, 400]
    with env.db.session() as session:
        assert len(session.scalars(select(Device)).all()) == 1


def test_expired_code_cannot_be_claimed(env: Env, owner: tuple[Any, str]) -> None:
    started = _start(owner)
    env.clock.advance(minutes=10)
    assert env.agent().claim(started["pairing_code"]).status_code == 400
    with env.db.session() as session:
        assert session.scalar(select(DevicePairing.state)) == "expired"


def test_unapproved_claim_expires_and_its_credential_dies(env: Env, owner: tuple[Any, str]) -> None:
    started = _start(owner)
    agent = env.agent()
    agent.claim(started["pairing_code"])
    env.clock.advance(minutes=10, seconds=1)
    late = _approve(owner, started["pairing"]["id"], agent.confirmation_code or "")
    assert late.status_code == 409 and late.json()["error"]["code"] == "pairing_not_awaiting_approval"
    assert agent.heartbeat().status_code == 401
    with env.db.session() as session:
        device = session.scalar(select(Device))
        assert device is not None and device.state == "revoked" and device.credential_digest is None
        assert device.revoked_reason == "pairing_expired"


def test_five_wrong_confirmations_reject_the_pairing(env: Env, owner: tuple[Any, str]) -> None:
    started = _start(owner)
    agent = env.agent()
    agent.claim(started["pairing_code"])
    wrong = "000000" if agent.confirmation_code != "000000" else "111111"
    for _ in range(5):
        assert _approve(owner, started["pairing"]["id"], wrong).status_code == 400
    assert _approve(owner, started["pairing"]["id"], agent.confirmation_code or "").status_code == 409
    assert agent.heartbeat().status_code == 401


def test_guessing_pairing_codes_is_rate_limited(env: Env, owner: tuple[Any, str]) -> None:
    code = _start(owner)["pairing_code"]
    guesser = env.agent()
    for _ in range(10):
        assert guesser.claim("ZZZZ-ZZZZ-ZZZZ").status_code == 400
    limited = guesser.claim(code)               # even the right code, from this client
    assert limited.status_code == 429 and limited.json()["error"]["code"] == "rate_limited"


def test_open_pairings_are_bounded(env: Env, owner: tuple[Any, str]) -> None:
    for i in range(MAX_OPEN_PAIRINGS):
        _start(owner, name=f"TEST_FIXTURE {i}")
    client, csrf = owner
    response = client.post(PAIRINGS, headers=owner_headers(csrf), json={"name": "one more", "platform": "linux"})
    assert response.status_code == 409 and response.json()["error"]["code"] == "too_many_open_pairings"


def test_owner_can_cancel_an_unclaimed_pairing(env: Env, owner: tuple[Any, str]) -> None:
    client, csrf = owner
    started = _start(owner)
    response = client.post(f"{PAIRINGS}/{started['pairing']['id']}/reject", headers=owner_headers(csrf))
    assert response.json()["state"] == "cancelled"
    assert env.agent().claim(started["pairing_code"]).status_code == 400


# ---------- credentials ----------


@pytest.mark.parametrize("header", ["", "Bearer", "Bearer aetherdev_" + "x" * 43, "Bearer not-a-device",
                                    "Basic dXNlcjpwYXNz", "Bearer aetherdev_" + "x" * 200])
def test_invalid_device_credentials_are_refused(env: Env, header: str) -> None:
    response = env.client().post("/api/v1/devices/self/heartbeat", headers={"Authorization": header},
                                 json={"agent_version": "0.0.0"})
    assert response.status_code == 401 and response.json()["error"]["code"] == "device_authentication_required"


def test_device_endpoints_refuse_browsers(env: Env, owner: tuple[Any, str]) -> None:
    client, csrf = owner
    agent = pair_device(env, client, csrf)
    from_page = env.client().post("/api/v1/devices/self/heartbeat", json={"agent_version": "0.0.0"},
                                  headers={**agent.auth, "Origin": DASHBOARD})
    assert from_page.status_code == 403 and from_page.json()["error"]["code"] == "browser_not_allowed"
    claim = env.client().post("/api/v1/devices/pair/claim", json={"pairing_code": "AAAA-BBBB-CCCC"},
                              headers={"Sec-Fetch-Site": "same-site"})
    assert claim.status_code == 403


def test_a_device_credential_is_not_an_owner_session(env: Env, owner: tuple[Any, str]) -> None:
    client, csrf = owner
    agent = pair_device(env, client, csrf)
    for method, path in [("GET", "/api/v1/devices"), ("POST", PAIRINGS), ("GET", "/api/v1/actions")]:
        assert agent.client.request(method, path, headers=agent.auth, json={}).status_code == 401


def test_revocation_stops_the_credential_at_once(env: Env, owner: tuple[Any, str]) -> None:
    client, csrf = owner
    agent = pair_device(env, client, csrf)
    assert agent.heartbeat().status_code == 200
    revoked = client.post(f"/api/v1/devices/{agent.device_id}/revoke", headers=owner_headers(csrf))
    assert revoked.status_code == 200 and revoked.json()["status"] == "revoked"
    assert agent.heartbeat().status_code == 401
    again = client.post(f"/api/v1/devices/{agent.device_id}/revoke", headers=owner_headers(csrf))
    assert again.status_code == 409
    with env.db.session() as session:
        events = session.scalars(select(AuditEvent.event).where(AuditEvent.device_id == agent.device_id)
                                 .order_by(AuditEvent.id)).all()
    assert events == ["device.pairing_claimed", "device.paired", "device.revoked"]


def test_credentials_are_stored_only_as_digests(env: Env, owner: tuple[Any, str]) -> None:
    client, csrf = owner
    started = _start(owner)
    agent = env.agent()
    agent.claim(started["pairing_code"])
    with env.db.session() as session:
        dump = " ".join(session.execute(text(
            "SELECT row_to_json(t)::text FROM (SELECT * FROM devices) t UNION ALL "
            "SELECT row_to_json(t)::text FROM (SELECT * FROM device_pairings) t UNION ALL "
            "SELECT row_to_json(t)::text FROM (SELECT * FROM audit_events) t")).scalars())
    for secret in [agent.credential, agent.confirmation_code, started["pairing_code"],
                   started["pairing_code"].replace("-", "")]:
        assert secret and secret not in dump


# ---------- database consistency ----------


@pytest.mark.parametrize("columns", [
    {"state": "paired", "credential_digest": None},                       # paired without a credential
    {"state": "revoked", "credential_digest": b"x" * 32},                 # revoked but still usable
    {"state": "revoked", "credential_digest": None},                      # revoked without when/why
    {"state": "pending", "credential_digest": b"short"},                  # not a SHA-256 digest
    {"state": "paired", "credential_digest": b"y" * 32, "paired_at": None},
    {"state": "unknown", "credential_digest": b"z" * 32},
    {"state": "pending", "credential_digest": b"w" * 32, "platform": "amiga"},
])
def test_database_rejects_inconsistent_devices(env: Env, columns: dict[str, Any]) -> None:
    values: dict[str, Any] = {"name": "TEST_FIXTURE", "platform": "linux", "created_at": env.clock.now,
                              "paired_at": env.clock.now if columns.get("state") == "paired" else None}
    values.update(columns)
    with env.db.session() as session:
        session.add(Device(**values))
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()
