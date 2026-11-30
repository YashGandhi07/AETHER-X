"""The authorized action framework: allowlist, lifecycle, approval, audit,
idempotency, concurrency and failure recovery.

Commits to the PostgreSQL TEST database (rows deleted before each test).
Execution is done by a TEST DOUBLE agent (account_support.FakeAgent) that
returns canned SYNTHETIC results; nothing is executed on any machine.
"""

from __future__ import annotations

import threading
import time
import uuid
from datetime import datetime, timezone
from itertools import product
from typing import Any

import pytest
from sqlalchemy import select

import aether_api.actions as actions_module
from aether_api.actions import MAX_OPEN_ACTIONS_PER_DEVICE, TERMINAL, TRANSITIONS, InvalidTransitionError, _transition
from aether_api.database import Database
from aether_api.db_models import ActionState, AuditEvent, DeviceAction

from .account_support import PASSWORD, Env, FakeAgent, login, make_env, owner_headers, pair_device

ACTIONS = "/api/v1/actions"


@pytest.fixture
def env(clean_test_db: Database) -> Env:
    return make_env(clean_test_db)


@pytest.fixture
def setup(env: Env) -> tuple[Any, str, FakeAgent]:
    client = env.client()
    csrf = login(client)
    return client, csrf, pair_device(env, client, csrf)


def _key() -> str:
    return uuid.uuid4().hex


def _request(client: Any, csrf: str, body: dict[str, Any], key: str | None = None) -> Any:
    return client.post(ACTIONS, json=body, headers={**owner_headers(csrf), "Idempotency-Key": key or _key()})


def _ping(agent: FakeAgent) -> dict[str, Any]:
    return {"device_id": str(agent.device_id), "type": "device.ping"}


def _pause(agent: FakeAgent, duration_s: int = 300) -> dict[str, Any]:
    return {"device_id": str(agent.device_id), "type": "monitoring.pause", "payload": {"duration_s": duration_s}}


def _trail(env: Env, action_id: str) -> list[tuple[str, str, str]]:
    with env.db.session() as session:
        rows = session.scalars(select(AuditEvent).where(AuditEvent.action_id == uuid.UUID(action_id))
                               .order_by(AuditEvent.id)).all()
    return [(row.event, row.outcome, row.actor_type) for row in rows]


# ---------- allowlist and payloads ----------


def test_catalogue_lists_allowed_and_planned_types(setup: tuple[Any, str, FakeAgent]) -> None:
    client, _, _ = setup
    items = {item["type"]: item for item in client.get(f"{ACTIONS}/types").json()["items"]}
    assert {t for t, i in items.items() if i["available"]} == {"device.ping", "telemetry.report", "monitoring.pause"}
    assert {t for t, i in items.items() if not i["available"]} == {
        "power.wake", "power.restart", "power.shutdown", "remote_desktop.start"}
    assert items["monitoring.pause"]["sensitive"] is True and items["device.ping"]["sensitive"] is False


@pytest.mark.parametrize("body", [
    {"type": "power.shutdown"},                                                # planned, not allowed
    {"type": "power.restart", "payload": {}},
    {"type": "shell.exec", "payload": {"command": "rm -rf /"}},                # never exists
    {"type": "device.ping", "payload": {"command": "whoami"}},                  # unknown payload field
    {"type": "monitoring.pause", "payload": {"duration_s": 5}},                # below bound
    {"type": "monitoring.pause", "payload": {"duration_s": 86400}},            # above bound
    {"type": "monitoring.pause", "payload": {"duration_s": "300"}},            # wrong type (strict)
    {"type": "telemetry.report", "payload": {"metrics": ["cpu", "cpu"]}},
    {"type": "telemetry.report", "payload": {"metrics": ["gpu"]}},
    {"type": "device.ping", "extra": True},
])
def test_only_allowlisted_types_with_valid_payloads_are_accepted(setup: tuple[Any, str, FakeAgent],
                                                                 body: dict[str, Any]) -> None:
    client, csrf, agent = setup
    response = _request(client, csrf, {"device_id": str(agent.device_id), **body})
    assert response.status_code == 422
    assert client.get(ACTIONS).json()["total"] == 0


def test_idempotency_key_is_required(setup: tuple[Any, str, FakeAgent]) -> None:
    client, csrf, agent = setup
    for headers in [owner_headers(csrf), {**owner_headers(csrf), "Idempotency-Key": "short"},
                    {**owner_headers(csrf), "Idempotency-Key": "x" * 16 + "!"}]:
        response = client.post(ACTIONS, json=_ping(agent), headers=headers)
        assert response.status_code == 422 and response.json()["error"]["code"] == "idempotency_key_required"


# ---------- lifecycle ----------


def test_non_sensitive_action_runs_to_success_with_audit_trail(env: Env, setup: tuple[Any, str, FakeAgent]) -> None:
    client, csrf, agent = setup
    created = _request(client, csrf, _ping(agent))
    assert created.status_code == 201
    action = created.json()["action"]
    assert action["state"] == "approved" and action["decided_by"] == "policy:not_sensitive"

    taken = agent.take()
    assert taken.status_code == 200 and taken.json()["id"] == action["id"] and taken.json()["type"] == "device.ping"
    assert agent.take().status_code == 204                           # handed out once
    done = agent.report(action["id"])
    assert done.status_code == 200 and done.json()["state"] == "succeeded"
    assert done.json()["result"] == {"agent_version": "0.0.0-test-fixture"}

    detail = client.get(f"{ACTIONS}/{action['id']}").json()
    assert [e["event"] for e in detail["audit"]] == [
        "action.requested", "action.approved", "action.started", "action.succeeded"]
    assert [e["actor"].split(":")[0] for e in detail["audit"]] == ["owner", "system", "device", "device"]
    assert _trail(env, action["id"])[0] == ("action.requested", "success", "owner")


def test_sensitive_action_waits_for_approval_with_password(env: Env, setup: tuple[Any, str, FakeAgent]) -> None:
    client, csrf, agent = setup
    action = _request(client, csrf, _pause(agent)).json()["action"]
    assert action["state"] == "awaiting_approval" and action["sensitive"] is True
    assert agent.take().status_code == 204                           # not available to the device yet

    wrong = client.post(f"{ACTIONS}/{action['id']}/approve", headers=owner_headers(csrf),
                        json={"password": "TEST_FIXTURE wrong"})
    assert wrong.status_code == 403 and wrong.json()["error"]["code"] == "reauthentication_failed"
    assert client.get(f"{ACTIONS}/{action['id']}").json()["action"]["state"] == "awaiting_approval"

    approved = client.post(f"{ACTIONS}/{action['id']}/approve", headers=owner_headers(csrf),
                           json={"password": PASSWORD})
    assert approved.status_code == 200 and approved.json()["decided_by"] == "owner:fixture_owner"
    assert agent.take().json()["payload"] == {"duration_s": 300}
    assert agent.report(action["id"], result={"paused_for_s": 300}).json()["state"] == "succeeded"
    assert [e[:2] for e in _trail(env, action["id"])] == [
        ("action.requested", "success"), ("action.approved", "denied"), ("action.approved", "success"),
        ("action.started", "success"), ("action.succeeded", "success")]


def test_approval_cannot_be_forged_without_the_session(setup: tuple[Any, str, FakeAgent], env: Env) -> None:
    client, csrf, agent = setup
    action = _request(client, csrf, _pause(agent)).json()["action"]
    stranger = env.client()
    assert stranger.post(f"{ACTIONS}/{action['id']}/approve", json={"password": PASSWORD}).status_code == 401
    no_csrf = client.post(f"{ACTIONS}/{action['id']}/approve", json={"password": PASSWORD},
                          headers={"Origin": "http://127.0.0.1:3000"})
    assert no_csrf.status_code == 403 and no_csrf.json()["error"]["code"] == "csrf_failed"
    by_device = agent.client.post(f"{ACTIONS}/{action['id']}/approve", headers=agent.auth,
                                  json={"password": PASSWORD})
    assert by_device.status_code == 401


def test_rejected_and_cancelled_actions_never_reach_the_device(setup: tuple[Any, str, FakeAgent]) -> None:
    client, csrf, agent = setup
    rejected = _request(client, csrf, _pause(agent)).json()["action"]
    assert client.post(f"{ACTIONS}/{rejected['id']}/reject", headers=owner_headers(csrf)).json()["state"] == "rejected"
    cancelled = _request(client, csrf, _ping(agent)).json()["action"]
    assert client.post(f"{ACTIONS}/{cancelled['id']}/cancel", headers=owner_headers(csrf)).json()["state"] == "cancelled"
    assert agent.take().status_code == 204


# ---------- invalid transitions ----------


def test_state_machine_allows_only_listed_transitions() -> None:
    now = datetime(2030, 1, 1, tzinfo=timezone.utc)
    for current, target in product(ActionState, ActionState):
        action = DeviceAction(state=current.value)
        if target in TRANSITIONS[current]:
            _transition(action, target, now)
            assert action.state == target
            assert (action.finished_at is not None) == (target in TERMINAL)
        else:
            with pytest.raises(InvalidTransitionError):
                _transition(action, target, now)
            assert action.state == current
    assert all(not TRANSITIONS[state] for state in TERMINAL)


def test_invalid_transitions_over_http(setup: tuple[Any, str, FakeAgent]) -> None:
    client, csrf, agent = setup
    ping = _request(client, csrf, _ping(agent)).json()["action"]
    approve = client.post(f"{ACTIONS}/{ping['id']}/approve", headers=owner_headers(csrf), json={"password": PASSWORD})
    assert approve.status_code == 409 and approve.json()["error"]["code"] == "invalid_transition"
    agent.take()
    cancel = client.post(f"{ACTIONS}/{ping['id']}/cancel", headers=owner_headers(csrf))
    assert cancel.status_code == 409 and cancel.json()["error"]["code"] == "action_running"
    assert agent.report(ping["id"]).status_code == 200
    again = agent.report(ping["id"])                                  # a replayed result
    assert again.status_code == 409 and again.json()["error"]["code"] == "invalid_transition"
    reject = client.post(f"{ACTIONS}/{ping['id']}/reject", headers=owner_headers(csrf))
    assert reject.status_code == 409


def test_results_are_validated_per_type(setup: tuple[Any, str, FakeAgent]) -> None:
    client, csrf, agent = setup
    ping = _request(client, csrf, _ping(agent)).json()["action"]
    agent.take()
    for body in [{"result": {"agent_version": "x", "files": ["/etc/passwd"]}}, {"result": {}},
                 {"result": None}, {"result": {"agent_version": "1.0"}, "error_code": "oops"}]:
        response = agent.report(ping["id"], **body)
        assert response.status_code == 422
    assert client.get(f"{ACTIONS}/{ping['id']}").json()["action"]["state"] == "running"
    assert agent.report(ping["id"], outcome="failed", error_code="agent_unavailable").json()["state"] == "failed"


# ---------- authorization between devices ----------


def test_a_device_cannot_take_or_report_another_devices_action(env: Env, setup: tuple[Any, str, FakeAgent]) -> None:
    client, csrf, agent = setup
    other = pair_device(env, client, csrf, name="TEST_FIXTURE other")
    action = _request(client, csrf, _ping(agent)).json()["action"]
    assert other.take().status_code == 204
    agent.take()
    stolen = other.report(action["id"])
    assert stolen.status_code == 404
    assert client.get(f"{ACTIONS}/{action['id']}").json()["action"]["state"] == "running"


def test_actions_need_a_paired_device(env: Env, setup: tuple[Any, str, FakeAgent]) -> None:
    client, csrf, agent = setup
    client.post(f"/api/v1/devices/{agent.device_id}/revoke", headers=owner_headers(csrf))
    response = _request(client, csrf, _ping(agent))
    assert response.status_code == 409 and response.json()["error"]["code"] == "device_not_paired"
    missing = _request(client, csrf, {"device_id": str(uuid.uuid4()), "type": "device.ping"})
    assert missing.status_code == 404


# ---------- idempotency and replay ----------


def test_repeated_request_returns_the_original_action(setup: tuple[Any, str, FakeAgent]) -> None:
    client, csrf, agent = setup
    key = _key()
    first = _request(client, csrf, _ping(agent), key)
    repeat = _request(client, csrf, _ping(agent), key)
    assert first.status_code == 201 and repeat.status_code == 200 and repeat.json()["replayed"] is True
    assert repeat.json()["action"]["id"] == first.json()["action"]["id"]
    conflict = _request(client, csrf, _pause(agent), key)
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "idempotency_conflict"
    assert client.get(ACTIONS).json()["total"] == 1


def test_concurrent_requests_with_one_key_create_one_action(env: Env, setup: tuple[Any, str, FakeAgent]) -> None:
    client, csrf, agent = setup
    key, statuses = _key(), []
    barrier = threading.Barrier(6)

    def send() -> None:
        barrier.wait()
        statuses.append(_request(client, csrf, _ping(agent), key).status_code)

    threads = [threading.Thread(target=send) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert sorted(statuses) == [200] * 5 + [201]
    assert client.get(ACTIONS).json()["total"] == 1


def test_concurrent_polls_hand_an_action_to_exactly_one_poll(env: Env, setup: tuple[Any, str, FakeAgent],
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    client, csrf, agent = setup
    _request(client, csrf, _ping(agent))
    # Widen the race: a poll pauses inside its transaction after selecting the
    # action, so without FOR UPDATE SKIP LOCKED every poll would take it.
    real = actions_module.audit.record
    monkeypatch.setattr(actions_module.audit, "record",
                        lambda *a, **k: (time.sleep(0.2) if a[2] == "action.started" else None, real(*a, **k))[1])
    results: list[int] = []
    barrier = threading.Barrier(6)

    def poll() -> None:
        barrier.wait()
        results.append(agent.take().status_code)

    threads = [threading.Thread(target=poll) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert sorted(results) == [200] + [204] * 5


def test_approve_and_cancel_race_has_one_winner(env: Env, setup: tuple[Any, str, FakeAgent]) -> None:
    client, csrf, agent = setup
    for _ in range(3):
        action = _request(client, csrf, _pause(agent)).json()["action"]
        outcomes: dict[str, int] = {}
        barrier = threading.Barrier(2)

        def approve() -> None:
            barrier.wait()
            outcomes["approve"] = client.post(f"{ACTIONS}/{action['id']}/approve", headers=owner_headers(csrf),
                                              json={"password": PASSWORD}).status_code

        def cancel() -> None:
            barrier.wait()
            outcomes["cancel"] = client.post(f"{ACTIONS}/{action['id']}/cancel",
                                             headers=owner_headers(csrf)).status_code

        threads = [threading.Thread(target=approve), threading.Thread(target=cancel)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        assert sorted(outcomes.values()) == [200, 409]
        final = client.get(f"{ACTIONS}/{action['id']}").json()["action"]["state"]
        assert final == ("approved" if outcomes["approve"] == 200 else "cancelled")
        if final == "approved":
            client.post(f"{ACTIONS}/{action['id']}/cancel", headers=owner_headers(csrf))


# ---------- failure recovery and bounds ----------


def test_unstarted_actions_expire(env: Env, setup: tuple[Any, str, FakeAgent]) -> None:
    client, csrf, agent = setup
    action = _request(client, csrf, _ping(agent)).json()["action"]
    env.clock.advance(minutes=15)
    assert agent.take().status_code == 204
    assert client.get(f"{ACTIONS}/{action['id']}").json()["action"]["state"] == "expired"


def test_running_action_without_a_report_fails_and_is_not_retried(env: Env, setup: tuple[Any, str, FakeAgent]) -> None:
    client, csrf, agent = setup
    action = _request(client, csrf, _ping(agent)).json()["action"]
    agent.take()
    env.clock.advance(minutes=5)
    detail = client.get(f"{ACTIONS}/{action['id']}").json()["action"]
    assert detail["state"] == "failed" and detail["error_code"] == "timed_out"
    assert agent.report(action["id"]).status_code == 409             # too late
    assert agent.take().status_code == 204                            # not handed out again


def test_revoking_a_device_ends_its_actions(env: Env, setup: tuple[Any, str, FakeAgent]) -> None:
    client, csrf, agent = setup
    running = _request(client, csrf, _ping(agent)).json()["action"]
    agent.take()
    queued = _request(client, csrf, _ping(agent)).json()["action"]
    waiting = _request(client, csrf, _pause(agent)).json()["action"]
    client.post(f"/api/v1/devices/{agent.device_id}/revoke", headers=owner_headers(csrf))
    states = {a["id"]: (a["state"], a["error_code"]) for a in client.get(ACTIONS).json()["items"]}
    assert states == {running["id"]: ("failed", "device_revoked"), queued["id"]: ("cancelled", None),
                      waiting["id"]: ("cancelled", None)}
    assert agent.report(running["id"]).status_code == 401


def test_open_actions_per_device_are_bounded(setup: tuple[Any, str, FakeAgent]) -> None:
    client, csrf, agent = setup
    for _ in range(MAX_OPEN_ACTIONS_PER_DEVICE):
        assert _request(client, csrf, _ping(agent)).status_code == 201
    full = _request(client, csrf, _ping(agent))
    assert full.status_code == 429 and full.json()["error"]["code"] == "action_queue_full"


def test_listing_filters_and_paginates(setup: tuple[Any, str, FakeAgent]) -> None:
    client, csrf, agent = setup
    for _ in range(3):
        _request(client, csrf, _ping(agent))
    _request(client, csrf, _pause(agent))
    page = client.get(ACTIONS, params={"limit": 2}).json()
    assert page["total"] == 4 and len(page["items"]) == 2
    waiting = client.get(ACTIONS, params={"state": "awaiting_approval"}).json()
    assert waiting["total"] == 1 and waiting["items"][0]["type"] == "monitoring.pause"
    assert client.get(ACTIONS, params={"state": "bogus"}).status_code == 422
