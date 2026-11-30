"""Regression tests for the browser and rate-limit security boundaries.

Commits to the PostgreSQL TEST database (rows deleted before each test). The
owner, password, devices and codes are SYNTHETIC TEST FIXTURES; the device is
a TEST DOUBLE agent (account_support.FakeAgent).

Threats covered:
* a script on the dashboard's own origin while the owner is signed in (for
  example another app later served on 127.0.0.1:3000): it has the cookie but
  must not be able to obtain the CSRF token or change anything;
* a page on another origin, including another port of the same host (same
  site, so the SameSite=Strict cookie IS sent);
* bursts of parallel password and pairing-code guesses, and restarts;
* secrets leaking into logs.
"""

from __future__ import annotations

import json
import logging
import threading
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from aether_api.auth import SESSION_COOKIE, AuthService, csrf_token_for
from aether_api.config import Settings
from aether_api.database import Database
from aether_api.db_models import AuditEvent, RateLimitAttempt
from aether_api.rate_limit import MemoryLimiter, PersistentLimiter, RateLimitedError, Rule
from aether_api.telemetry import TelemetryService

from .account_support import DASHBOARD, OWNER, PASSWORD, Env, FakeAgent, login, make_env, owner_headers, pair_device
from .test_telemetry_reliability import ScriptedCollector

OTHER_PORT_SAME_HOST = "http://127.0.0.1:5173"   # same site as the API, not an allowed origin


@pytest.fixture
def env(clean_test_db: Database) -> Env:
    return make_env(clean_test_db, telemetry_service=TelemetryService(ScriptedCollector()))


def _owner_writes(agent: FakeAgent) -> list[tuple[str, dict[str, Any] | None]]:
    device = str(agent.device_id)
    return [
        ("/api/v1/devices/pairings", {"name": "TEST_FIXTURE x", "platform": "linux"}),
        (f"/api/v1/devices/{device}/revoke", None),
        ("/api/v1/actions", {"device_id": device, "type": "device.ping"}),
        ("/api/v1/telemetry/stop", None),
        ("/api/v1/auth/sessions/revoke-all", None),
    ]


# ---------- the CSRF token is never handed out by a read ----------


def test_session_state_never_contains_the_csrf_token(env: Env) -> None:
    client = env.client()
    token = login(client)
    for headers in [{}, {"Origin": DASHBOARD}, {"Sec-Fetch-Site": "same-origin", "Origin": DASHBOARD}]:
        body = client.get("/api/v1/auth/session", headers=headers).json()
        assert body["authenticated"] is True and body["csrf_token"] is None
        assert token not in json.dumps(body)


def test_same_origin_script_with_the_cookie_but_no_token_cannot_change_anything(env: Env) -> None:
    owner = env.client()
    csrf = login(owner)
    agent = pair_device(env, owner, csrf)
    # The "other app": same origin, same browser cookie, but it only sees what reads return.
    intruder = env.client()
    intruder.cookies.set(SESSION_COOKIE, owner.cookies[SESSION_COOKIE], path="/api/v1/")
    leaked = " ".join(intruder.get(path, headers={"Origin": DASHBOARD}).text for path in [
        "/api/v1/auth/session", "/api/v1/devices", "/api/v1/devices/pairings", "/api/v1/actions",
        "/api/v1/actions/types", f"/api/v1/devices/{agent.device_id}"])
    assert csrf not in leaked
    for path, body in _owner_writes(agent):
        response = intruder.post(path, json=body, headers={"Origin": DASHBOARD, "Idempotency-Key": "k" * 16})
        assert response.status_code == 403 and response.json()["error"]["code"] == "csrf_failed", path
    wrong_unlock = intruder.post("/api/v1/auth/unlock", json={"password": "TEST_FIXTURE guess"},
                                 headers={"Origin": DASHBOARD})
    assert wrong_unlock.status_code == 403 and wrong_unlock.json()["error"]["code"] == "reauthentication_failed"
    # Nothing changed: the device is still paired and monitoring was not stopped.
    assert owner.get(f"/api/v1/devices/{agent.device_id}").json()["registration"] == "paired"
    assert owner.get("/api/v1/telemetry/stream/status").json()["stopped"] is False
    assert owner.get("/api/v1/actions").json()["total"] == 0


def test_unlock_returns_the_token_only_for_the_password(env: Env) -> None:
    client = env.client()
    token = login(client)
    client2 = env.client()                                      # e.g. the same browser after a reload
    client2.cookies.set(SESSION_COOKIE, client.cookies[SESSION_COOKIE], path="/api/v1/")
    unlocked = client2.post("/api/v1/auth/unlock", json={"password": PASSWORD}, headers={"Origin": DASHBOARD})
    assert unlocked.status_code == 200 and unlocked.json()["csrf_token"] == token
    assert unlocked.headers["cache-control"] == "no-store"
    with env.db.session() as session:
        assert session.scalars(select(AuditEvent.outcome).where(AuditEvent.event == "auth.unlock")).all() == ["success"]
    assert env.client().post("/api/v1/auth/unlock", json={"password": PASSWORD}).status_code == 401  # no session
    foreign = client2.post("/api/v1/auth/unlock", json={"password": PASSWORD},
                           headers={"Origin": "https://evil.example"})
    assert foreign.status_code == 403 and foreign.json()["error"]["code"] == "origin_not_allowed"


def test_unlock_guesses_share_the_sign_in_limit(env: Env) -> None:
    client = env.client()
    login(client)
    for _ in range(5):
        assert client.post("/api/v1/auth/unlock", json={"password": "TEST_FIXTURE no"}).status_code == 403
    limited = client.post("/api/v1/auth/unlock", json={"password": PASSWORD})
    assert limited.status_code == 429


def test_logout_works_without_the_token_but_not_cross_origin(env: Env) -> None:
    client = env.client()
    login(client)
    cookie = client.cookies[SESSION_COOKIE]
    assert client.post("/api/v1/auth/logout", headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.post("/api/v1/auth/logout", headers={"Origin": DASHBOARD}).status_code == 204
    replay = env.client()
    replay.cookies.set(SESSION_COOKIE, cookie, path="/api/v1/")
    assert replay.get("/api/v1/devices").status_code == 401


# ---------- other origins ----------


@pytest.mark.parametrize("origin", [OTHER_PORT_SAME_HOST, "http://localhost:5173", "https://evil.example",
                                    "http://127.0.0.1:3000.evil.example", "null"])
def test_other_origins_are_refused_even_with_the_cookie(env: Env, origin: str) -> None:
    owner = env.client()
    csrf = login(owner)
    agent = pair_device(env, owner, csrf)
    for method, path in [("GET", "/api/v1/devices"), ("GET", "/api/v1/auth/session"),
                         ("POST", "/api/v1/auth/unlock"), *[("POST", p) for p, _ in _owner_writes(agent)]]:
        # Even a page that somehow knew the token is refused by origin.
        response = owner.request(method, path, json={"password": PASSWORD},
                                 headers={"Origin": origin, "X-CSRF-Token": csrf})
        assert response.status_code == 403 and response.json()["error"]["code"] == "origin_not_allowed", path
    preflight = owner.options("/api/v1/devices/pairings", headers={
        "Origin": origin, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "x-csrf-token"})
    assert "access-control-allow-origin" not in preflight.headers


def test_owner_cookie_is_not_a_device_credential(env: Env) -> None:
    owner = env.client()
    csrf = login(owner)
    pair_device(env, owner, csrf)
    for path in ["/api/v1/devices/self/heartbeat", "/api/v1/devices/self/actions/next"]:
        assert owner.post(path, json={"agent_version": "0"}).status_code == 401


def test_csrf_token_of_one_session_does_not_work_for_another(env: Env) -> None:
    first, second = env.client(), env.client()
    first_token = login(first)
    login(second)
    response = second.post("/api/v1/devices/pairings", json={"name": "x", "platform": "linux"},
                           headers=owner_headers(first_token))
    assert response.status_code == 403 and response.json()["error"]["code"] == "csrf_failed"


# ---------- rate limits: exact under concurrency, persistent across restarts ----------


def test_parallel_password_guesses_cannot_exceed_the_limit(env: Env) -> None:
    statuses: list[int] = []
    barrier = threading.Barrier(12)

    def guess() -> None:
        client = env.client()
        barrier.wait()
        statuses.append(client.post("/api/v1/auth/login",
                                    json={"username": OWNER, "password": "TEST_FIXTURE guess"}).status_code)

    threads = [threading.Thread(target=guess) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert statuses.count(401) == 5 and statuses.count(429) == 7


def test_parallel_pairing_code_guesses_cannot_exceed_the_limit(env: Env) -> None:
    statuses: list[int] = []
    barrier = threading.Barrier(15)

    def guess() -> None:
        agent = FakeAgent(env.client())
        barrier.wait()
        statuses.append(agent.claim("ZZZZ-ZZZZ-ZZZZ").status_code)

    threads = [threading.Thread(target=guess) for _ in range(15)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert statuses.count(400) == 10 and statuses.count(429) == 5


def test_limits_survive_a_restart(env: Env, clean_test_db: Database) -> None:
    client = env.client()
    for _ in range(5):
        client.post("/api/v1/auth/login", json={"username": OWNER, "password": "TEST_FIXTURE guess"})
    restarted = make_env(clean_test_db, create_owner=False)    # a new process: fresh services, same database
    restarted.clock.now = env.clock.now
    response = restarted.client().post("/api/v1/auth/login", json={"username": OWNER, "password": PASSWORD})
    assert response.status_code == 429


def test_successful_sign_in_clears_the_clients_failures(env: Env) -> None:
    client = env.client()
    for _ in range(4):
        client.post("/api/v1/auth/login", json={"username": OWNER, "password": "TEST_FIXTURE guess"})
    login(client)
    for _ in range(5):
        assert client.post("/api/v1/auth/login",
                           json={"username": OWNER, "password": "TEST_FIXTURE guess"}).status_code == 401


def test_rate_limit_rows_hold_no_secrets_and_are_pruned(env: Env) -> None:
    client = env.client()
    client.post("/api/v1/auth/login", json={"username": OWNER, "password": "TEST_FIXTURE secret guess"})
    FakeAgent(env.client()).claim("QQQQ-QQQQ-QQQQ")
    with env.db.session() as session:
        rows = session.scalars(select(RateLimitAttempt)).all()
    assert {(r.scope, r.key) for r in rows} == {("login", "client:127.0.0.1"), ("login", "global"),
                                                ("pairing_claim", "client:127.0.0.1"), ("pairing_claim", "global")}
    env.clock.advance(days=1, seconds=1)
    client.post("/api/v1/auth/login", json={"username": OWNER, "password": "TEST_FIXTURE guess"})
    with env.db.session() as session:
        assert len(session.scalars(select(RateLimitAttempt)).all()) == 2   # only the new attempt's rows


def test_memory_limiter_counts_reservations_per_key() -> None:
    rules = [Rule("client:a", 2, 60), Rule("global", 3, 60)]
    now = [0.0]
    memory = MemoryLimiter(clock=lambda: now[0])
    first = memory.reserve("login", rules)
    memory.reserve("login", rules)
    with pytest.raises(RateLimitedError) as info:      # client:a is full
        memory.reserve("login", rules)
    assert info.value.retry_after_s == 60
    first.release()                                   # a success gives its slots back
    memory.reserve("login", rules)                    # client:a 2/2, global 2/3
    memory.reserve("login", [Rule("client:b", 2, 60), Rule("global", 3, 60)])   # global 3/3
    with pytest.raises(RateLimitedError):
        memory.reserve("login", [Rule("client:c", 2, 60), Rule("global", 3, 60)])
    now[0] = 61                                       # the window passes
    memory.reserve("login", rules)


# ---------- secrets never reach the logs ----------


def test_secrets_never_appear_in_logs(env: Env, caplog: pytest.LogCaptureFixture,
                                      capfd: pytest.CaptureFixture[str]) -> None:
    caplog.set_level(logging.DEBUG)
    owner = env.client()
    owner.post("/api/v1/auth/login", json={"username": OWNER, "password": "TEST_FIXTURE wrong password"})
    csrf = login(owner)
    created = owner.post("/api/v1/devices/pairings", headers=owner_headers(csrf),
                         json={"name": "TEST_FIXTURE logged", "platform": "linux"}).json()
    agent = FakeAgent(env.client())
    agent.claim(created["pairing_code"])
    owner.post(f"/api/v1/devices/pairings/{created['pairing']['id']}/approve", headers=owner_headers(csrf),
               json={"confirmation_code": agent.confirmation_code})
    agent.heartbeat()
    owner.post("/api/v1/auth/unlock", json={"password": PASSWORD})
    action = owner.post("/api/v1/actions", headers={**owner_headers(csrf), "Idempotency-Key": "s" * 20},
                        json={"device_id": str(agent.device_id), "type": "monitoring.pause",
                              "payload": {"duration_s": 60}}).json()["action"]
    owner.post(f"/api/v1/actions/{action['id']}/approve", headers=owner_headers(csrf), json={"password": PASSWORD})
    owner.post("/api/v1/auth/login", json={"username": OWNER, "password": "x" * 300})  # validation error path
    logs = caplog.text + "".join(capfd.readouterr())
    secrets = [PASSWORD, "TEST_FIXTURE wrong password", owner.cookies[SESSION_COOKIE], csrf,
               created["pairing_code"], created["pairing_code"].replace("-", ""), agent.credential or "",
               agent.confirmation_code or "", "x" * 300]
    for secret in secrets:
        assert secret and secret not in logs
    assert "request" in logs   # the access log did run


def test_auth_service_default_limiter_is_persistent(clean_test_db: Database) -> None:
    assert isinstance(AuthService(clean_test_db, Settings()).limiter, PersistentLimiter)
    assert csrf_token_for("a") != csrf_token_for("b")
