"""Device registration: owner-approved pairing, device credentials, revocation.

Pairing (every step is explicit and expires):

1. The signed-in owner creates a pairing for a named device. The response
   shows a single-use pairing code ONCE (only its digest is stored). It
   expires after PAIRING_CODE_TTL.
2. The device's agent sends the code to ``/devices/pair/claim``. The code is
   consumed atomically (row lock): a second use, even concurrently, fails.
   The device receives its credential and a 6-digit confirmation code to
   display. The credential is NOT accepted yet: the device is ``pending``.
3. The owner types the confirmation code shown on the device to approve.
   That proves the device they are looking at is the one that claimed the
   code (a stolen code is useless without it). Five wrong entries reject the
   pairing. Approval must happen within APPROVAL_TTL of the claim.

Only then does the device become ``paired`` and its credential work.
Rejection, expiry and revocation destroy the credential's digest, so the
credential can never be accepted again.

Device credentials are 256-bit random bearer secrets with a recognisable
prefix (so secret scanners can find leaked ones); the database stores only
their SHA-256 digest. Device ids are random UUIDs: no hardware identifier is
stored or exposed.

Status semantics: ``registration`` (pending/paired/revoked) is stored.
``connectivity`` is derived: ``online`` only if the device authenticated
within ONLINE_WINDOW_S; otherwise ``offline``, which means "no recent
authenticated contact" and says nothing about power. What a device reports
about itself is shown as reported, with its time, never as verified.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable, Literal, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit, security
from .audit import Actor
from .auth import utc_now
from .database import Database
from .db_models import (
    ActionState,
    Device,
    DeviceAction,
    DevicePairing,
    DeviceState,
    PairingState,
)
from .errors import ConflictError, NotFoundError, ServiceError
from .rate_limit import FailureLimiter

logger = logging.getLogger("aether.api.devices")

PAIRING_CODE_TTL = timedelta(minutes=10)
APPROVAL_TTL = timedelta(minutes=10)
MAX_CONFIRMATION_ATTEMPTS = 5
MAX_OPEN_PAIRINGS = 5
ONLINE_WINDOW_S = 90                 # agents report every 30 s; three missed reports = offline
CREDENTIAL_PREFIX = "aetherdev_"
CLAIM_FAILURES_PER_CLIENT = 10       # wrong pairing codes per 10 minutes
CLAIM_FAILURES_GLOBAL = 30
CLAIM_WINDOW_S = 10 * 60

DEVICE_SCOPES = frozenset({"device:report", "actions:execute"})

Connectivity = Literal["online", "offline", "not_applicable"]


class PairingCodeInvalidError(ServiceError):
    # Unknown, expired and already-used codes look the same to the caller.
    status, code, message = 400, "pairing_code_invalid", "The pairing code is invalid or has expired."


class ConfirmationMismatchError(ServiceError):
    status, code, message = 400, "confirmation_mismatch", "The confirmation code does not match."


class DeviceAuthenticationError(ServiceError):
    status, code, message = 401, "device_authentication_required", "A valid device credential is required."


class DeviceNotApprovedError(ServiceError):
    status, code, message = 403, "device_not_approved", "This device has not been approved yet."


@dataclass(frozen=True)
class DevicePrincipal:
    device_id: uuid.UUID
    name: str

    @property
    def actor(self) -> Actor:
        return Actor("device", str(self.device_id))

    @property
    def scopes(self) -> frozenset[str]:
        return DEVICE_SCOPES


@dataclass(frozen=True)
class NewPairing:
    pairing: DevicePairing
    code: str                      # shown once to the owner


@dataclass(frozen=True)
class Claim:
    device_id: uuid.UUID
    credential: str                # returned once to the device
    confirmation_code: str         # the device displays it; the owner types it
    approval_expires_at: datetime


def connectivity(device: Device, now: datetime) -> Connectivity:
    if device.state != DeviceState.PAIRED:
        return "not_applicable"
    if device.last_seen_at is not None and (now - device.last_seen_at).total_seconds() <= ONLINE_WINDOW_S:
        return "online"
    return "offline"


class DeviceService:
    def __init__(self, database: Database, *, clock: Callable[[], datetime] = utc_now,
                 claim_limiter: Optional[FailureLimiter] = None) -> None:
        self._database = database
        self._clock = clock
        self.claim_limiter = claim_limiter or FailureLimiter(CLAIM_FAILURES_PER_CLIENT, CLAIM_WINDOW_S)
        self._global_claim_limiter = FailureLimiter(CLAIM_FAILURES_GLOBAL, CLAIM_WINDOW_S)

    def now(self) -> datetime:
        return self._clock()

    # ---------- owner: pairing ----------

    def create_pairing(self, actor: Actor, name: str, platform: str) -> NewPairing:
        now = self.sweep()
        with self._database.session() as session:
            open_count = len(session.scalars(select(DevicePairing.id).where(DevicePairing.state.in_(
                (PairingState.AWAITING_DEVICE, PairingState.AWAITING_APPROVAL)))).all())
            if open_count >= MAX_OPEN_PAIRINGS:
                raise ConflictError(f"At most {MAX_OPEN_PAIRINGS} pairings can be open at once; "
                                    "cancel one first.", code="too_many_open_pairings")
            code = security.new_pairing_code()
            pairing = DevicePairing(code_digest=security.digest(code), name=name, platform=platform,
                                    created_at=now, code_expires_at=now + PAIRING_CODE_TTL)
            session.add(pairing)
            session.flush()
            audit.record(session, actor, "device.pairing_created", "success",
                         details={"pairing_id": str(pairing.id), "name": name, "platform": platform})
        return NewPairing(pairing=pairing, code=security.format_pairing_code(code))

    def list_open_pairings(self) -> list[DevicePairing]:
        now = self.sweep()
        with self._database.session() as session:
            return list(session.scalars(select(DevicePairing).where(DevicePairing.state.in_(
                (PairingState.AWAITING_DEVICE, PairingState.AWAITING_APPROVAL)))
                .order_by(DevicePairing.created_at.desc())))

    def approve(self, actor: Actor, pairing_id: uuid.UUID, confirmation_code: str) -> Device:
        now = self.sweep()
        with self._database.session() as session:
            pairing = self._locked_pairing(session, pairing_id)
            if pairing.state != PairingState.AWAITING_APPROVAL:
                raise ConflictError("This pairing is not waiting for approval.",
                                    code="pairing_not_awaiting_approval")
            device = session.get(Device, pairing.device_id, with_for_update=True)
            assert device is not None and device.state == DeviceState.PENDING
            if not security.digests_match(confirmation_code.strip(), pairing.confirmation_digest):
                pairing.failed_confirmations += 1
                remaining = MAX_CONFIRMATION_ATTEMPTS - pairing.failed_confirmations
                if remaining <= 0:
                    self._finish_pairing(session, pairing, device, PairingState.REJECTED,
                                         "confirmation_failed", now)
                audit.record(session, actor, "device.pairing_approved", "denied", device_id=device.id,
                             details={"pairing_id": str(pairing.id), "reason": "confirmation_mismatch",
                                      "attempts_left": max(remaining, 0)})
                failed = ConfirmationMismatchError(
                    "The confirmation code does not match. " + (
                        f"{remaining} attempt(s) left." if remaining > 0
                        else "The pairing was rejected; start a new one."))
            else:
                failed = None
                pairing.state, pairing.decided_at = PairingState.APPROVED, now
                device.state, device.paired_at = DeviceState.PAIRED, now
                audit.record(session, actor, "device.paired", "success", device_id=device.id,
                             details={"pairing_id": str(pairing.id), "name": device.name})
        if failed is not None:        # raised after the attempt count is committed
            raise failed
        return device

    def reject(self, actor: Actor, pairing_id: uuid.UUID) -> DevicePairing:
        """Rejects a claimed pairing or cancels an unclaimed one."""
        now = self.sweep()
        with self._database.session() as session:
            pairing = self._locked_pairing(session, pairing_id)
            if pairing.state == PairingState.AWAITING_DEVICE:
                pairing.state, pairing.decided_at = PairingState.CANCELLED, now
                audit.record(session, actor, "device.pairing_cancelled", "success",
                             details={"pairing_id": str(pairing.id)})
            elif pairing.state == PairingState.AWAITING_APPROVAL:
                device = session.get(Device, pairing.device_id, with_for_update=True)
                assert device is not None
                self._finish_pairing(session, pairing, device, PairingState.REJECTED, "pairing_rejected", now)
                audit.record(session, actor, "device.pairing_rejected", "success", device_id=device.id,
                             details={"pairing_id": str(pairing.id)})
            else:
                raise ConflictError("This pairing is already finished.", code="pairing_finished")
        return pairing

    # ---------- device: claim ----------

    def claim(self, code: str, client: str) -> Claim:
        client_key = f"client:{client}"
        self.claim_limiter.check(client_key)
        self._global_claim_limiter.check("global")
        now = self.sweep()
        normalized = security.normalize_pairing_code(code)
        with self._database.session() as session:
            pairing = session.scalar(select(DevicePairing).where(
                DevicePairing.code_digest == security.digest(normalized)).with_for_update())
            usable = (pairing is not None and pairing.state == PairingState.AWAITING_DEVICE
                      and now < pairing.code_expires_at)
            if not usable:
                self.claim_limiter.failure(client_key)
                self._global_claim_limiter.failure("global")
                if pairing is not None:   # a real code used twice, late or after cancellation: replay
                    audit.record(session, audit.ANONYMOUS, "device.pairing_claimed", "denied",
                                 details={"pairing_id": str(pairing.id), "reason": f"pairing_{pairing.state}",
                                          "client": client})
            else:
                assert pairing is not None
                credential = CREDENTIAL_PREFIX + security.new_token()
                confirmation = security.new_confirmation_code()
                device = Device(name=pairing.name, platform=pairing.platform, state=DeviceState.PENDING,
                                credential_digest=security.digest(credential), created_at=now)
                session.add(device)
                session.flush()
                pairing.state = PairingState.AWAITING_APPROVAL
                pairing.claimed_at, pairing.device_id = now, device.id
                pairing.confirmation_digest = security.digest(confirmation)
                pairing.approval_expires_at = now + APPROVAL_TTL
                audit.record(session, Actor("device", str(device.id)), "device.pairing_claimed", "success",
                             device_id=device.id, details={"pairing_id": str(pairing.id), "client": client})
                claim = Claim(device_id=device.id, credential=credential, confirmation_code=confirmation,
                              approval_expires_at=pairing.approval_expires_at)
        if not usable:
            raise PairingCodeInvalidError()
        self.claim_limiter.reset(client_key)
        return claim

    # ---------- owner: devices ----------

    def list_devices(self) -> list[Device]:
        with self._database.session() as session:
            return list(session.scalars(select(Device).order_by(Device.created_at.desc())))

    def get_device(self, device_id: uuid.UUID) -> Device:
        with self._database.session() as session:
            device = session.get(Device, device_id)
            if device is None:
                raise NotFoundError("Device not found.")
            return device

    def revoke(self, actor: Actor, device_id: uuid.UUID) -> Device:
        """Destroys the credential and cancels the device's unstarted actions."""
        now = self._clock()
        with self._database.session() as session:
            device = session.get(Device, device_id, with_for_update=True)
            if device is None:
                raise NotFoundError("Device not found.")
            if device.state == DeviceState.REVOKED:
                raise ConflictError("This device is already revoked.", code="device_revoked")
            pairing = session.scalar(select(DevicePairing).where(
                DevicePairing.device_id == device.id).with_for_update())
            if pairing is not None and pairing.state == PairingState.AWAITING_APPROVAL:
                pairing.state, pairing.decided_at = PairingState.REJECTED, now
            self._revoke_device(session, device, "revoked_by_owner", now)
            audit.record(session, actor, "device.revoked", "success", device_id=device.id,
                         details={"name": device.name})
        return device

    # ---------- device credential ----------

    def authenticate(self, credential: Optional[str]) -> DevicePrincipal:
        """Raises DeviceAuthenticationError (unknown/revoked) or DeviceNotApprovedError (pending)."""
        if not credential or not credential.startswith(CREDENTIAL_PREFIX) or len(credential) > 128:
            raise DeviceAuthenticationError()
        with self._database.session() as session:
            device = session.scalar(select(Device).where(
                Device.credential_digest == security.digest(credential)))
            if device is None or device.state == DeviceState.REVOKED:
                raise DeviceAuthenticationError()
            if device.state == DeviceState.PENDING:
                raise DeviceNotApprovedError()
            return DevicePrincipal(device_id=device.id, name=device.name)

    def heartbeat(self, principal: DevicePrincipal, report: dict[str, Any]) -> Device:
        now = self._clock()
        with self._database.session() as session:
            device = session.get(Device, principal.device_id, with_for_update=True)
            if device is None or device.state != DeviceState.PAIRED:   # revoked meanwhile
                raise DeviceAuthenticationError()
            device.last_seen_at = now
            device.last_report, device.last_report_at = report, now
        return device

    # ---------- helpers ----------

    def _locked_pairing(self, session: Session, pairing_id: uuid.UUID) -> DevicePairing:
        pairing = session.get(DevicePairing, pairing_id, with_for_update=True)
        if pairing is None:
            raise NotFoundError("Pairing not found.")
        return pairing

    def _finish_pairing(self, session: Session, pairing: DevicePairing, device: Device,
                        state: PairingState, reason: str, now: datetime) -> None:
        pairing.state, pairing.decided_at = state, now
        self._revoke_device(session, device, reason, now)

    def _revoke_device(self, session: Session, device: Device, reason: str, now: datetime) -> None:
        device.state, device.credential_digest = DeviceState.REVOKED, None
        device.revoked_at, device.revoked_reason = now, reason
        # Unstarted actions can never run now; running ones can never report back.
        for action in session.scalars(select(DeviceAction).where(
                DeviceAction.device_id == device.id,
                DeviceAction.state.in_((ActionState.REQUESTED, ActionState.AWAITING_APPROVAL,
                                        ActionState.APPROVED, ActionState.RUNNING))).with_for_update()):
            if action.state == ActionState.RUNNING:
                action.state, action.error_code = ActionState.FAILED, "device_revoked"
            else:
                action.state = ActionState.CANCELLED
            action.finished_at = now
            audit.record(session, audit.SYSTEM, f"action.{action.state}", "success", device_id=device.id,
                         action_id=action.id, details={"reason": "device_revoked"})

    def sweep(self) -> datetime:
        """Expires overdue pairings in a transaction of its own (so a refusal
        later in the caller's transaction cannot roll the expiry back); returns now."""
        now = self._clock()
        with self._database.session() as session:
            self._expire_pairings(session, now)
        return now

    def _expire_pairings(self, session: Session, now: datetime) -> None:
        stale = session.scalars(select(DevicePairing).where(
            ((DevicePairing.state == PairingState.AWAITING_DEVICE) & (DevicePairing.code_expires_at <= now))
            | ((DevicePairing.state == PairingState.AWAITING_APPROVAL)
               & (DevicePairing.approval_expires_at <= now))).with_for_update(skip_locked=True))
        for pairing in stale:
            device = (session.get(Device, pairing.device_id, with_for_update=True)
                      if pairing.device_id is not None else None)
            if device is not None:
                self._finish_pairing(session, pairing, device, PairingState.EXPIRED, "pairing_expired", now)
            else:
                pairing.state, pairing.decided_at = PairingState.EXPIRED, now
            audit.record(session, audit.SYSTEM, "device.pairing_expired", "success",
                         device_id=pairing.device_id, details={"pairing_id": str(pairing.id)})
