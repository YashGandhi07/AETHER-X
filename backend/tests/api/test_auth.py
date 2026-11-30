"""Owner authentication: account creation, login, sessions, CSRF, rate limits.

Commits to the PostgreSQL TEST database (rows deleted before each test).
The owner and password are SYNTHETIC TEST FIXTURES (see account_support).
"""

from __future__ import annotations

import io
import json
from typing import Any

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError, ProgrammingError

from aether_api import manage
from aether_api.auth import (
    MAX_ACTIVE_SESSIONS,
    SESSION_COOKIE,
    AuthService,
    InvalidUsernameError,
    OwnerExistsError,
    csrf_token_for,
)
from aether_api.config import Settings
from aether_api.database import Database
from aether_api.db_models import AuditEvent, AuthSession, OwnerAccount
from aether_api.security import PasswordPolicyError

from .account_support import DASHBOARD, OWNER, PASSWORD, Env, login, make_env, owner_headers
from .test_telemetry_reliability import ScriptedCollector

SESSION = "/api/v1/auth/session"
LOGIN = "/api/v1/auth/login"
LOGOUT = "/api/v1/auth/logout"
REVOKE_ALL = "/api/v1/auth/sessions/revoke-all"


@pytest.fixture
def env(clean_test_db: Database) -> Env:
    return make_env(clean_test_db)


def _events(db: Database, event: str) -> list[AuditEvent]:
    with db.session() as session:
        return list(session.scalars(select(AuditEvent).where(AuditEvent.event == event).order_by(AuditEvent.id)))


# ---------- account creation ----------


def test_no_account_exists_until_created_explicitly(clean_test_db: Database) -> None:
    env = make_env(clean_test_db, create_owner=False)
    client = env.client()
    assert client.get(SESSION).json() == {
        "owner_initialized": False, "authenticated": False, "username": None, "expires_at_utc": None,
        "absolute_expires_at_utc": None, "csrf_token": None}
    # No default credentials work, and no HTTP endpoint creates an account.
    for username, password in [("admin", "admin"), ("owner", "password"), (OWNER, PASSWORD)]:
        response = client.post(LOGIN, json={"username": username, "password": password})
        assert response.status_code == 401 and response.json()["error"]["code"] == "invalid_credentials"
    assert client.post("/api/v1/auth/register", json={}).status_code in (404, 405)
    with clean_test_db.session() as session:
        assert session.scalar(select(OwnerAccount)) is None


def test_create_owner_validates_and_allows_only_one(clean_test_db: Database) -> None:
    auth = AuthService(clean_test_db, Settings())
    with pytest.raises(InvalidUsernameError):
        auth.create_owner("Bad Name!", PASSWORD)
    for weak in ["short", "aaaaaaaaaaaaaaaa", f"x{OWNER}x-long-enough", "x" * 300]:
        with pytest.raises(PasswordPolicyError):
            auth.create_owner(OWNER, weak)
    auth.create_owner(OWNER, PASSWORD)
    with pytest.raises(OwnerExistsError):
        auth.create_owner("another_owner", PASSWORD)
    with clean_test_db.session() as session:  # the database itself refuses a second owner
        session.add(OwnerAccount(id=2, username="second", password_hash="$argon2id$x"))
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()


def test_password_is_stored_only_as_an_argon2id_hash(env: Env) -> None:
    with env.db.session() as session:
        stored = session.scalar(select(OwnerAccount.password_hash))
    assert stored is not None and stored.startswith("$argon2id$v=19$m=65536,t=3,p=4$")
    assert PASSWORD not in stored
    with env.db.session() as session:
        dump = session.execute(text("SELECT row_to_json(a)::text FROM audit_events a")).scalars().all()
    assert all(PASSWORD not in row for row in dump)


def test_manage_command_creates_owner_from_stdin(clean_test_db: Database, monkeypatch: pytest.MonkeyPatch,
                                                 capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(PASSWORD + "\n"))
    assert manage.main(["create-owner", "--username", OWNER, "--password-stdin"], clean_test_db) == 0
    assert manage.main(["status"], clean_test_db) == 0
    monkeypatch.setattr("sys.stdin", io.StringIO(PASSWORD + "\n"))
    assert manage.main(["create-owner", "--username", "other", "--password-stdin"], clean_test_db) == 1
    monkeypatch.setattr("sys.stdin", io.StringIO("weak\n"))
    assert manage.main(["reset-password", "--password-stdin"], clean_test_db) == 2
    out = capsys.readouterr()
    assert "exists" in out.out and "already exists" in out.err and PASSWORD not in out.out + out.err


# ---------- login ----------


def test_login_sets_a_hardened_cookie_and_stores_only_a_digest(env: Env) -> None:
    client = env.client()
    response = client.post(LOGIN, json={"username": OWNER, "password": PASSWORD}, headers={"Origin": DASHBOARD})
    assert response.status_code == 200
    body = response.json()
    assert body["authenticated"] and body["username"] == OWNER and body["csrf_token"]
    cookie = response.headers["set-cookie"]
    token = client.cookies[SESSION_COOKIE]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie and "Path=/api/v1/" in cookie
    assert "Secure" not in cookie  # local http development; AETHER_SESSION_COOKIE_SECURE=1 for HTTPS
    assert token not in response.text  # the token travels only in the cookie
    assert body["csrf_token"] == csrf_token_for(token) and body["csrf_token"] != token
    with env.db.session() as session:
        rows = session.execute(text("SELECT row_to_json(s)::text FROM auth_sessions s")).scalars().all()
    assert len(rows) == 1 and token not in rows[0]
    assert response.headers["cache-control"] == "no-store"


def test_secure_cookie_when_configured(clean_test_db: Database) -> None:
    env = make_env(clean_test_db, settings=Settings(session_cookie_secure=True))
    response = env.client().post(LOGIN, json={"username": OWNER, "password": PASSWORD})
    assert "Secure" in response.headers["set-cookie"]


def test_wrong_username_and_wrong_password_look_identical(env: Env) -> None:
    client = env.client()
    wrong_password = client.post(LOGIN, json={"username": OWNER, "password": "TEST_FIXTURE wrong one"})
    wrong_user = client.post(LOGIN, json={"username": "nobody_here", "password": PASSWORD})
    assert wrong_password.status_code == wrong_user.status_code == 401
    strip = lambda r: {**r.json()["error"], "request_id": None}  # noqa: E731
    assert strip(wrong_password) == strip(wrong_user)
    assert SESSION_COOKIE not in client.cookies
    denied = _events(env.db, "auth.login")
    assert [e.outcome for e in denied] == ["denied", "denied"]
    assert all(set(e.details) == {"reason", "client"} for e in denied)  # no attempted username or password


def test_failed_logins_are_rate_limited_per_client(env: Env) -> None:
    client = env.client()
    for _ in range(5):
        assert client.post(LOGIN, json={"username": OWNER, "password": "TEST_FIXTURE wrong"}).status_code == 401
    limited = client.post(LOGIN, json={"username": OWNER, "password": PASSWORD})  # even the right password
    assert limited.status_code == 429 and limited.json()["error"]["code"] == "rate_limited"
    assert 1 <= int(limited.headers["retry-after"]) <= 900
    other_client = env.client(("127.0.0.2", 50000))
    assert other_client.post(LOGIN, json={"username": OWNER, "password": PASSWORD}).status_code == 200
    env.clock.advance(seconds=901)  # the window passes
    assert client.post(LOGIN, json={"username": OWNER, "password": PASSWORD}).status_code == 200


@pytest.mark.parametrize("body", [{}, {"username": OWNER}, {"username": OWNER, "password": 123},
                                  {"username": OWNER, "password": "x" * 2000},
                                  {"username": OWNER, "password": PASSWORD, "admin": True}])
def test_login_input_is_validated_without_echo(env: Env, body: dict[str, Any]) -> None:
    response = env.client().post(LOGIN, json=body)
    assert response.status_code == 422 and PASSWORD not in response.text and "x" * 50 not in response.text


def test_login_refuses_remote_clients_and_foreign_origins(env: Env) -> None:
    remote = env.client(("192.168.1.20", 50000)).post(LOGIN, json={"username": OWNER, "password": PASSWORD})
    assert remote.status_code == 403 and remote.json()["error"]["code"] == "local_only"
    foreign = env.client().post(LOGIN, json={"username": OWNER, "password": PASSWORD},
                                headers={"Origin": "https://evil.example"})
    assert foreign.status_code == 403 and foreign.json()["error"]["code"] == "origin_not_allowed"


# ---------- protected endpoints ----------

PROTECTED = [("GET", "/api/v1/devices"), ("GET", "/api/v1/devices/pairings"),
             ("POST", "/api/v1/devices/pairings"), ("GET", "/api/v1/actions"),
             ("GET", "/api/v1/actions/types"), ("POST", "/api/v1/actions"),
             ("POST", "/api/v1/auth/logout"), ("POST", REVOKE_ALL)]


@pytest.mark.parametrize("method,path", PROTECTED)
def test_owner_endpoints_need_a_session(env: Env, method: str, path: str) -> None:
    client = env.client()
    assert client.request(method, path, json={}).status_code == 401
    client.cookies.set(SESSION_COOKIE, "forged-" + "a" * 40, path="/api/v1/")
    response = client.request(method, path, json={})
    assert response.status_code == 401 and response.json()["error"]["code"] == "authentication_required"


def test_writes_need_the_csrf_token(env: Env) -> None:
    client = env.client()
    csrf = login(client)
    body = {"name": "TEST_FIXTURE device", "platform": "linux"}
    for headers in [{"Origin": DASHBOARD}, {"Origin": DASHBOARD, "X-CSRF-Token": "wrong"},
                    {"X-CSRF-Token": csrf_token_for("another-session-token")}]:
        response = client.post("/api/v1/devices/pairings", json=body, headers=headers)
        assert response.status_code == 403 and response.json()["error"]["code"] == "csrf_failed"
    assert client.post("/api/v1/devices/pairings", json=body, headers=owner_headers(csrf)).status_code == 201
    # Reads need the session but not the token.
    assert client.get("/api/v1/devices").status_code == 200


def test_existing_read_only_dashboard_still_works_without_signing_in(env: Env) -> None:
    client = env.client()
    for path in ["/api/v1/health", "/api/v1/system", "/api/v1/telemetry/stream/status"]:
        assert client.get(path, headers={"Origin": DASHBOARD}).status_code == 200


def test_browser_can_use_local_controls_only_when_signed_in(clean_test_db: Database) -> None:
    env = make_env(clean_test_db, telemetry_service=__import__(
        "aether_api.telemetry", fromlist=["TelemetryService"]).TelemetryService(ScriptedCollector()))
    client = env.client()
    stop = "/api/v1/telemetry/stop"
    refused = client.post(stop, headers={"Origin": DASHBOARD})
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "browser_write_not_allowed"
    csrf = login(client)
    no_token = client.post(stop, headers={"Origin": DASHBOARD})
    assert no_token.status_code == 403 and no_token.json()["error"]["code"] == "csrf_failed"
    assert client.post(stop, headers=owner_headers(csrf)).status_code == 200
    assert client.post("/api/v1/telemetry/resume", headers=owner_headers(csrf)).status_code == 200
    # curl-style local clients (no Origin) keep working without a session.
    assert env.client().post(stop).status_code == 200


# ---------- expiry, logout, revocation ----------


def test_session_expires_after_inactivity(env: Env) -> None:
    client = env.client()
    login(client)
    env.clock.advance(seconds=7199)
    assert client.get("/api/v1/devices").status_code == 200   # use extends the idle window
    env.clock.advance(seconds=7199)
    assert client.get("/api/v1/devices").status_code == 200
    env.clock.advance(seconds=7201)
    assert client.get("/api/v1/devices").status_code == 401
    state = client.get(SESSION)
    assert state.json()["authenticated"] is False and SESSION_COOKIE in state.headers["set-cookie"]
    with env.db.session() as session:
        assert session.scalar(select(AuthSession.revoked_reason)) == "expired"


def test_session_has_an_absolute_lifetime_even_when_active(env: Env) -> None:
    client = env.client()
    login(client)
    for _ in range(11):                     # active every hour for 11 hours
        env.clock.advance(hours=1)
        assert client.get("/api/v1/devices").status_code == 200
    env.clock.advance(hours=1)              # 12 h after login
    assert client.get("/api/v1/devices").status_code == 401


def test_logout_ends_the_session_and_the_old_cookie_stops_working(env: Env) -> None:
    client = env.client()
    csrf = login(client)
    token = client.cookies[SESSION_COOKIE]
    response = client.post(LOGOUT, headers=owner_headers(csrf))
    assert response.status_code == 204 and 'aether_session=""' in response.headers["set-cookie"]
    replay = env.client()
    replay.cookies.set(SESSION_COOKIE, token, path="/api/v1/")
    assert replay.get("/api/v1/devices").status_code == 401
    assert [e.outcome for e in _events(env.db, "auth.logout")] == ["success"]


def test_revoke_all_ends_every_session(env: Env) -> None:
    first, second = env.client(), env.client()
    csrf = login(first)
    login(second)
    assert first.post(REVOKE_ALL, headers=owner_headers(csrf)).json() == {"sessions_ended": 2}
    assert first.get("/api/v1/devices").status_code == 401
    assert second.get("/api/v1/devices").status_code == 401


def test_password_reset_ends_sessions_and_replaces_the_password(env: Env) -> None:
    client = env.client()
    login(client)
    new_password = "TEST_FIXTURE another horse 77"
    assert env.auth.reset_password(new_password) == 1
    assert client.get("/api/v1/devices").status_code == 401
    assert env.client().post(LOGIN, json={"username": OWNER, "password": PASSWORD}).status_code == 401
    assert env.client().post(LOGIN, json={"username": OWNER, "password": new_password}).status_code == 200


def test_active_sessions_are_capped(env: Env) -> None:
    clients = [env.client() for _ in range(MAX_ACTIVE_SESSIONS + 1)]
    for index, client in enumerate(clients):
        env.clock.advance(seconds=61)
        login(client)
    assert clients[0].get("/api/v1/devices").status_code == 401   # the least recently used one
    assert all(c.get("/api/v1/devices").status_code == 200 for c in clients[1:])


def test_audit_log_is_append_only(env: Env) -> None:
    login(env.client())
    with env.db.session() as session:
        with pytest.raises(ProgrammingError, match="append-only"):
            session.execute(update(AuditEvent).values(outcome="denied"))
        session.rollback()
        with pytest.raises(ProgrammingError, match="append-only"):
            session.execute(text("DELETE FROM audit_events"))
        session.rollback()
    assert [e.event for e in _events(env.db, "auth.login")] == ["auth.login"]
    assert json.dumps([e.details for e in _events(env.db, "auth.login")]).find(PASSWORD) == -1
