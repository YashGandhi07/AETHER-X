"""Owner authentication: one owner account, browser sessions, CSRF tokens.

Account: created only by ``python -m aether_api.manage create-owner`` (an
explicit, interactive command on this machine). There is no default account
or password, and no HTTP endpoint can create one.

Sessions: a successful login creates a random 256-bit token, sent to the
browser as an HttpOnly, SameSite=Strict cookie scoped to the API path. The
database stores only its SHA-256 digest. A session ends at whichever comes
first: ``session_max_age_s`` after login (absolute), ``session_idle_timeout_s``
after the last authenticated request (idle), logout, or revocation
(``revoke_all``, a password reset, or exceeding MAX_ACTIVE_SESSIONS).

CSRF: every state-changing browser request must carry ``X-CSRF-Token``,
equal to HMAC-SHA256(session token, "aether-csrf-v1"). Only code that can
read the session's own API responses (an allowed origin, via CORS) learns it;
a forged cross-site request cannot. The custom header also forces a CORS
preflight, which only the configured origins pass.

Brute force: password guesses (sign-in, unlock, approvals) are limited per
client and globally (see LOGIN_*), persistently in PostgreSQL (see
rate_limit.py), and every failure costs a full Argon2id verification,
including for unknown usernames, so timing does not reveal whether a
username exists.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import audit, security
from .audit import Actor
from .config import Settings
from .database import Database
from .db_models import AuthSession, OwnerAccount
from .errors import ServiceError
from .network import rate_limit_key
from .rate_limit import Limiter, PersistentLimiter, RateLimitedError, Rule

logger = logging.getLogger("aether.api.auth")

SESSION_COOKIE = "aether_session"
SESSION_COOKIE_PATH = "/api/v1/"          # never sent to the dashboard's own pages
CSRF_HEADER = "X-CSRF-Token"
MAX_ACTIVE_SESSIONS = 10
TOUCH_INTERVAL_S = 60                      # how often last_seen_at is written back
LOGIN_FAILURES_PER_CLIENT = 5              # per 15 minutes
LOGIN_FAILURES_GLOBAL = 50                 # per 15 minutes, all clients together
LOGIN_WINDOW_S = 15 * 60
_CSRF_CONTEXT = b"aether-csrf-v1"
_USERNAME = re.compile(security.USERNAME_PATTERN)

# Scopes held by an authenticated owner session. Device credentials hold
# their own, narrower scopes (aether_api.devices).
OWNER_SCOPES = frozenset({
    "devices:read", "devices:manage", "actions:read", "actions:request", "actions:approve",
    "telemetry:control", "sessions:manage",
})


def _login_rules(client: str) -> list[Rule]:
    return [Rule(f"client:{rate_limit_key(client)}", LOGIN_FAILURES_PER_CLIENT, LOGIN_WINDOW_S),
            Rule("global", LOGIN_FAILURES_GLOBAL, LOGIN_WINDOW_S)]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class OwnerExistsError(Exception):
    """An owner account already exists; there can be only one."""


class OwnerMissingError(Exception):
    """No owner account has been created yet."""


class InvalidCredentialsError(ServiceError):
    """Wrong username or password (deliberately not saying which)."""

    status, code, message = 401, "invalid_credentials", "The username or password is incorrect."


class InvalidUsernameError(ValueError):
    pass


@dataclass(frozen=True)
class NewSession:
    token: str                 # goes into the cookie, never into a response body
    csrf_token: str
    info: "SessionInfo"


@dataclass(frozen=True)
class SessionInfo:
    session_id: uuid.UUID
    username: str
    created_at: datetime
    expires_at: datetime       # the earlier of the absolute and idle limits
    absolute_expires_at: datetime

    @property
    def actor(self) -> Actor:
        return Actor("owner", self.username)

    @property
    def scopes(self) -> frozenset[str]:
        return OWNER_SCOPES


def csrf_token_for(session_token: str) -> str:
    mac = hmac.new(session_token.encode("utf-8"), _CSRF_CONTEXT, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode("ascii")


def csrf_matches(session_token: str, presented: Optional[str]) -> bool:
    if not presented or len(presented) > 128:
        return False
    return hmac.compare_digest(csrf_token_for(session_token), presented)


def validate_username(username: str) -> str:
    username = username.strip().lower()
    if not _USERNAME.fullmatch(username):
        raise InvalidUsernameError(
            "Use 3-32 characters: lowercase letters, digits, '.', '_' or '-', starting with a letter.")
    return username


class AuthService:
    def __init__(self, database: Database, settings: Settings, *,
                 clock: Callable[[], datetime] = utc_now,
                 limiter: Optional[Limiter] = None) -> None:
        self._database = database
        self._idle = timedelta(seconds=settings.session_idle_timeout_s)
        self._max_age = timedelta(seconds=settings.session_max_age_s)
        self._clock = clock
        # Persistent by default: limits survive restarts and are shared by processes.
        self.limiter: Limiter = limiter or PersistentLimiter(database, clock=clock)

    # ---------- account (command line only) ----------

    def owner_exists(self) -> bool:
        with self._database.session() as session:
            return session.get(OwnerAccount, 1) is not None

    def create_owner(self, username: str, password: str) -> None:
        """Raises OwnerExistsError, InvalidUsernameError or PasswordPolicyError."""
        username = validate_username(username)
        security.check_password_policy(password, username)
        password_hash = security.hash_password(password)
        try:
            with self._database.session() as session:
                if session.get(OwnerAccount, 1) is not None:
                    raise OwnerExistsError()
                now = self._clock()
                session.add(OwnerAccount(id=1, username=username, password_hash=password_hash,
                                         created_at=now, password_changed_at=now))
                session.flush()
                audit.record(session, audit.SYSTEM, "auth.owner_created", "success",
                             details={"username": username})
        except IntegrityError:  # created concurrently
            raise OwnerExistsError() from None
        logger.info("owner account created", extra={"fields": {"username": username}})

    def reset_password(self, password: str) -> int:
        """Sets a new password and ends every session. Returns sessions ended."""
        with self._database.session() as session:
            owner = session.get(OwnerAccount, 1, with_for_update=True)
            if owner is None:
                raise OwnerMissingError()
            security.check_password_policy(password, owner.username)
            owner.password_hash = security.hash_password(password)
            owner.password_changed_at = self._clock()
            ended = self._revoke_all(session, "password_reset")
            audit.record(session, audit.SYSTEM, "auth.password_reset", "success",
                         details={"sessions_ended": ended})
        return ended

    # ---------- login / sessions ----------

    def login(self, username: str, password: str, client: str) -> NewSession:
        """Raises RateLimitedError or InvalidCredentialsError."""
        try:
            reservation = self.limiter.reserve("login", _login_rules(client))
        except RateLimitedError:
            self._audit_login_denied(client, "rate_limited")
            raise
        with self._database.session() as session:
            owner = session.get(OwnerAccount, 1)
            stored = owner.password_hash if owner is not None else None
            name_ok = owner is not None and hmac.compare_digest(
                owner.username.encode(), username.strip().lower().encode())
            password_ok = security.verify_password(stored, password)  # always does the work
            if not (name_ok and password_ok):     # the reserved attempt stays counted
                audit.record(session, audit.ANONYMOUS, "auth.login", "denied",
                             details={"reason": "invalid_credentials", "client": client})
                raise_after_commit = True
            else:
                raise_after_commit = False
                assert owner is not None
                if security.password_needs_rehash(owner.password_hash):
                    owner.password_hash = security.hash_password(password)
                token = security.new_token()
                now = self._clock()
                row = AuthSession(owner_id=1, token_digest=security.digest(token), created_at=now,
                                  last_seen_at=now, expires_at=now + self._max_age)
                session.add(row)
                session.flush()
                self._limit_active_sessions(session, now)
                audit.record(session, Actor("owner", owner.username), "auth.login", "success",
                             details={"session_id": str(row.id), "client": client})
                info = self._info(row, owner.username)
        if raise_after_commit:          # the denial's audit record is committed first
            raise InvalidCredentialsError()
        reservation.release()
        self.limiter.forget("login", f"client:{rate_limit_key(client)}")
        return NewSession(token=token, csrf_token=csrf_token_for(token), info=info)

    def authenticate(self, token: Optional[str]) -> Optional[SessionInfo]:
        """The live session for a cookie value, or None (unknown, expired, revoked)."""
        if not token or len(token) > 128:
            return None
        now = self._clock()
        with self._database.session() as session:
            row = session.scalar(select(AuthSession).where(
                AuthSession.token_digest == security.digest(token)))
            if row is None or row.revoked_at is not None:
                return None
            if now >= row.expires_at or now >= row.last_seen_at + self._idle:
                row.revoked_at, row.revoked_reason = now, "expired"
                return None
            if (now - row.last_seen_at).total_seconds() >= TOUCH_INTERVAL_S:
                row.last_seen_at = now
            owner = session.get(OwnerAccount, row.owner_id)
            if owner is None:
                return None
            return self._info(row, owner.username)

    def logout(self, info: SessionInfo) -> None:
        with self._database.session() as session:
            session.execute(update(AuthSession).where(
                AuthSession.id == info.session_id, AuthSession.revoked_at.is_(None)).values(
                revoked_at=self._clock(), revoked_reason="logout"))
            audit.record(session, info.actor, "auth.logout", "success",
                         details={"session_id": str(info.session_id)})

    def revoke_all(self, actor: Actor, reason: str = "revoked_by_owner") -> int:
        with self._database.session() as session:
            ended = self._revoke_all(session, reason)
            audit.record(session, actor, "auth.sessions_revoked", "success",
                         details={"sessions_ended": ended, "reason": reason})
        return ended

    def verify_owner_password(self, info: SessionInfo, password: str, client: str,
                              event: Optional[str] = None) -> bool:
        """Step-up check (unlock, sensitive approvals); shares the sign-in limits.
        With ``event``, the outcome is audited under that name."""
        reservation = self.limiter.reserve("login", _login_rules(client))
        with self._database.session() as session:
            owner = session.get(OwnerAccount, 1)
            ok = security.verify_password(owner.password_hash if owner else None, password)
            if event is not None:
                audit.record(session, info.actor, event, "success" if ok else "denied",
                             details={"session_id": str(info.session_id)} if ok
                             else {"session_id": str(info.session_id), "reason": "wrong_password"})
        if ok:
            reservation.release()
        return ok

    # ---------- helpers ----------

    def _revoke_all(self, session: Session, reason: str) -> int:
        result = session.execute(update(AuthSession).where(AuthSession.revoked_at.is_(None)).values(
            revoked_at=self._clock(), revoked_reason=reason))
        return int(result.rowcount or 0)  # type: ignore[attr-defined]

    def _limit_active_sessions(self, session: Session, now: datetime) -> None:
        active = list(session.scalars(select(AuthSession).where(
            AuthSession.revoked_at.is_(None), AuthSession.expires_at > now)
            .order_by(AuthSession.last_seen_at.desc()).offset(MAX_ACTIVE_SESSIONS)))
        for row in active:
            row.revoked_at, row.revoked_reason = now, "session_limit"

    def _info(self, row: AuthSession, username: str) -> SessionInfo:
        return SessionInfo(session_id=row.id, username=username, created_at=row.created_at,
                           expires_at=min(row.expires_at, row.last_seen_at + self._idle),
                           absolute_expires_at=row.expires_at)

    def _audit_login_denied(self, client: str, reason: str) -> None:
        # Server log only: refused attempts are unbounded, the audit table must not be.
        logger.warning("login refused", extra={"fields": {"reason": reason, "client": client}})
