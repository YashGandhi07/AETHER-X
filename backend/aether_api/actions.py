"""Authorized device actions: an allowlist, a state machine and an audit trail.

The server never executes anything on a device. It records requests,
enforces who may request and approve them, and hands APPROVED actions to the
target device's agent, which reports the outcome. No action runs a shell
command or accepts free-form commands: every type is listed in ACTIONS with
a strict payload model, and the database rejects any other type.

Lifecycle (validated by ``_transition``; anything else is refused):

    requested ─┬─> approved ───────────┬─> running ─┬─> succeeded
               │     (not sensitive)   │            └─> failed
               └─> awaiting_approval ──┤
                     ├─> rejected      ├─> cancelled   (owner, before it runs)
                     ├─> cancelled     └─> expired     (not started in time)
                     └─> expired

* Sensitive types wait for the owner's explicit approval, which requires
  re-entering the password (step-up); requesting alone never approves.
* Idempotency: each request carries an Idempotency-Key. Repeating it with the
  same request returns the original action; with a different request it is
  refused. A key is never reused for a second action.
* Exactly-once hand-off: a device takes an action with ``SELECT ... FOR
  UPDATE SKIP LOCKED``, so concurrent polls never receive the same action,
  and only the device it targets can take it or report on it.
* Cancellation is allowed only before an action starts. Once running, the
  device may already be acting, so it must report the real outcome; a
  running action that does not report by its deadline is marked failed
  (``timed_out``), never retried automatically.
* Bounds: at most MAX_OPEN_ACTIONS_PER_DEVICE unfinished actions per device,
  4 KiB payloads, 16 KiB results, and every action expires if not started.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Any, Callable, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import audit
from .audit import Actor
from .auth import utc_now
from .database import Database
from .db_models import IMPLEMENTED_ACTION_TYPES, ActionState, AuditEvent, Device, DeviceAction, DeviceState
from .errors import ConflictError, NotFoundError, ServiceError

logger = logging.getLogger("aether.api.actions")

ACTION_START_TTL = timedelta(minutes=15)       # must be taken by the device within this
ACTION_RUN_TIMEOUT = timedelta(minutes=5)      # must report within this once taken
MAX_OPEN_ACTIONS_PER_DEVICE = 20
IDEMPOTENCY_KEY_PATTERN = r"^[A-Za-z0-9_-]{16,64}$"


# ---------- payloads and results (strict: unknown fields are rejected) ----------


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class NoPayload(_Strict):
    pass


class TelemetryReportPayload(_Strict):
    metrics: list[Literal["cpu", "memory", "uptime"]] = Field(min_length=1, max_length=3)

    @field_validator("metrics")
    @classmethod
    def _unique(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("metrics must not repeat")
        return value


class MonitoringPausePayload(_Strict):
    duration_s: int = Field(ge=60, le=3600, description="how long the agent pauses its own monitoring")


class PingResult(_Strict):
    agent_version: str = Field(pattern=r"^[0-9A-Za-z.+-]{1,32}$")


class TelemetryReportResult(_Strict):
    cpu_utilization_percent: Optional[float] = Field(default=None, ge=0, le=100)
    memory_utilization_percent: Optional[float] = Field(default=None, ge=0, le=100)
    uptime_s: Optional[float] = Field(default=None, ge=0)


class MonitoringPauseResult(_Strict):
    paused_for_s: int = Field(ge=0, le=3600)


@dataclass(frozen=True)
class ActionSpec:
    type: str
    title: str
    description: str
    sensitive: bool
    request_scope: str
    payload: type[_Strict]
    result: type[_Strict]


ACTIONS: dict[str, ActionSpec] = {spec.type: spec for spec in (
    ActionSpec("device.ping", "Ping", "Ask the device's agent to answer with its version.",
               False, "actions:request", NoPayload, PingResult),
    ActionSpec("telemetry.report", "Report telemetry", "Ask the device to report current readings.",
               False, "actions:request", TelemetryReportPayload, TelemetryReportResult),
    ActionSpec("monitoring.pause", "Pause monitoring",
               "Ask the device's agent to pause its own monitoring for a while.",
               True, "actions:request", MonitoringPausePayload, MonitoringPauseResult),
)}

# Shown as "coming later"; requests for them are refused (they are not in the
# allowlist above, nor in the database's CHECK constraint).
PLANNED_ACTIONS: dict[str, str] = {
    "power.wake": "Wake the device (Wake-on-LAN)",
    "power.restart": "Restart the device",
    "power.shutdown": "Shut the device down",
    "remote_desktop.start": "Start a remote desktop session",
}

# A real check, not an assert: it also runs under `python -O`.
if tuple(ACTIONS) != IMPLEMENTED_ACTION_TYPES:
    raise RuntimeError("ACTIONS is out of sync with db_models.IMPLEMENTED_ACTION_TYPES")


class _Request(_Strict):
    # Not strict: JSON carries UUIDs as strings (still validated as a UUID).
    device_id: Annotated[uuid.UUID, Field(strict=False)]


class PingRequest(_Request):
    type: Literal["device.ping"]
    payload: NoPayload = NoPayload()


class TelemetryReportRequest(_Request):
    type: Literal["telemetry.report"]
    payload: TelemetryReportPayload


class MonitoringPauseRequest(_Request):
    type: Literal["monitoring.pause"]
    payload: MonitoringPausePayload


ActionRequest = Annotated[Union[PingRequest, TelemetryReportRequest, MonitoringPauseRequest],
                          Field(discriminator="type")]
ACTION_REQUEST = TypeAdapter(ActionRequest)


# ---------- state machine ----------

TERMINAL = frozenset({ActionState.REJECTED, ActionState.SUCCEEDED, ActionState.FAILED,
                      ActionState.CANCELLED, ActionState.EXPIRED})
TRANSITIONS: dict[ActionState, frozenset[ActionState]] = {
    ActionState.REQUESTED: frozenset({ActionState.AWAITING_APPROVAL, ActionState.APPROVED}),
    ActionState.AWAITING_APPROVAL: frozenset({ActionState.APPROVED, ActionState.REJECTED,
                                              ActionState.CANCELLED, ActionState.EXPIRED}),
    ActionState.APPROVED: frozenset({ActionState.RUNNING, ActionState.CANCELLED, ActionState.EXPIRED}),
    ActionState.RUNNING: frozenset({ActionState.SUCCEEDED, ActionState.FAILED}),
    **{state: frozenset() for state in TERMINAL},
}


class InvalidTransitionError(ConflictError):
    code = "invalid_transition"

    def __init__(self, current: str, target: str) -> None:
        super().__init__(f"The action is {current}; it cannot become {target}.")
        self.current, self.target = current, target


class IdempotencyConflictError(ConflictError):
    code = "idempotency_conflict"
    message = "This Idempotency-Key was already used for a different request."


class ReauthenticationFailedError(ServiceError):
    status, code, message = 403, "reauthentication_failed", "The password is incorrect."


class InsufficientScopeError(ServiceError):
    status, code, message = 403, "insufficient_scope", "This credential may not do that."


def _transition(action: DeviceAction, target: ActionState, now: datetime) -> None:
    current = ActionState(action.state)
    if target not in TRANSITIONS[current]:
        raise InvalidTransitionError(current, target)
    action.state = target
    if target == ActionState.RUNNING:
        action.started_at, action.run_deadline_at = now, now + ACTION_RUN_TIMEOUT
    if target in TERMINAL:
        action.finished_at = now


def request_digest(device_id: uuid.UUID, action_type: str, payload: dict[str, Any]) -> bytes:
    canonical = json.dumps({"device_id": str(device_id), "type": action_type, "payload": payload},
                           sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).digest()


@dataclass(frozen=True)
class Requested:
    action: DeviceAction
    replayed: bool          # True when an earlier request with the same key is returned


@dataclass(frozen=True)
class ActionPage:
    items: list[DeviceAction]
    total: int


class ActionService:
    def __init__(self, database: Database, *, clock: Callable[[], datetime] = utc_now) -> None:
        self._database = database
        self._clock = clock

    def now(self) -> datetime:
        return self._clock()

    # ---------- owner ----------

    def request(self, actor: Actor, scopes: frozenset[str], body: Any, idempotency_key: str) -> Requested:
        request: Union[PingRequest, TelemetryReportRequest, MonitoringPauseRequest] = (
            body if isinstance(body, _Request) else ACTION_REQUEST.validate_python(body))
        spec = ACTIONS[request.type]
        if spec.request_scope not in scopes:
            raise InsufficientScopeError()
        payload = request.payload.model_dump(mode="json")
        digest = request_digest(request.device_id, request.type, payload)
        now = self.sweep()
        try:
            with self._database.session() as session:
                existing = self._by_key(session, actor.label, idempotency_key)
                if existing is not None:
                    return self._replay(existing, digest)
                device = session.get(Device, request.device_id, with_for_update=True)
                if device is None:
                    raise NotFoundError("Device not found.")
                if device.state != DeviceState.PAIRED:
                    raise ConflictError("Actions can only target a paired device.", code="device_not_paired")
                open_count = session.scalar(select(func.count()).select_from(DeviceAction).where(
                    DeviceAction.device_id == device.id,
                    DeviceAction.state.not_in([s.value for s in TERMINAL]))) or 0
                if open_count >= MAX_OPEN_ACTIONS_PER_DEVICE:
                    raise ServiceError("Too many unfinished actions for this device.", status=429,
                                       code="action_queue_full", headers={"Retry-After": "60"})
                action = DeviceAction(
                    device_id=device.id, action_type=request.type, payload=payload, sensitive=spec.sensitive,
                    state=ActionState.REQUESTED, requested_by=actor.label, idempotency_key=idempotency_key,
                    request_digest=digest, created_at=now, expires_at=now + ACTION_START_TTL)
                session.add(action)
                session.flush()
                audit.record(session, actor, "action.requested", "success", device_id=device.id,
                             action_id=action.id, details={"type": request.type, "sensitive": spec.sensitive})
                if spec.sensitive:
                    _transition(action, ActionState.AWAITING_APPROVAL, now)
                else:
                    _transition(action, ActionState.APPROVED, now)
                    action.decided_at, action.decided_by = now, "policy:not_sensitive"
                    audit.record(session, audit.SYSTEM, "action.approved", "success", device_id=device.id,
                                 action_id=action.id, details={"reason": "not_sensitive"})
        except IntegrityError:
            # The same key was committed concurrently: answer like a repeat.
            with self._database.session() as session:
                existing = self._by_key(session, actor.label, idempotency_key)
            if existing is None:
                raise
            return self._replay(existing, digest)
        return Requested(action=action, replayed=False)

    def approve(self, actor: Actor, action_id: uuid.UUID, reauthenticated: bool) -> DeviceAction:
        if not reauthenticated:
            with self._database.session() as session:
                audit.record(session, actor, "action.approved", "denied", action_id=self._known(session, action_id),
                             details={"reason": "reauthentication_failed"})
            raise ReauthenticationFailedError()
        return self._decide(actor, action_id, ActionState.APPROVED, "action.approved")

    def reject(self, actor: Actor, action_id: uuid.UUID) -> DeviceAction:
        return self._decide(actor, action_id, ActionState.REJECTED, "action.rejected")

    def cancel(self, actor: Actor, action_id: uuid.UUID) -> DeviceAction:
        now = self.sweep()
        with self._database.session() as session:
            action = self._locked(session, action_id)
            if action.state == ActionState.RUNNING:
                raise ConflictError("The device has already started this action; it cannot be cancelled "
                                    "safely. Wait for its result.", code="action_running")
            _transition(action, ActionState.CANCELLED, now)
            audit.record(session, actor, "action.cancelled", "success", device_id=action.device_id,
                         action_id=action.id)
        return action

    def list(self, *, state: Optional[str], device_id: Optional[uuid.UUID], limit: int,
             offset: int) -> ActionPage:
        now = self.sweep()
        with self._database.session() as session:
            query = select(DeviceAction)
            if state is not None:
                query = query.where(DeviceAction.state == state)
            if device_id is not None:
                query = query.where(DeviceAction.device_id == device_id)
            total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
            items = list(session.scalars(query.order_by(DeviceAction.created_at.desc(), DeviceAction.id)
                                         .limit(limit).offset(offset)))
        return ActionPage(items=items, total=total)

    def get(self, action_id: uuid.UUID) -> tuple[DeviceAction, list[AuditEvent]]:
        now = self.sweep()
        with self._database.session() as session:
            action = session.get(DeviceAction, action_id)
            if action is None:
                raise NotFoundError("Action not found.")
            events = list(session.scalars(select(AuditEvent).where(AuditEvent.action_id == action_id)
                                          .order_by(AuditEvent.id)))
        return action, events

    # ---------- device ----------

    def take_next(self, device: Actor, device_id: uuid.UUID) -> Optional[DeviceAction]:
        """The oldest approved action for this device, now running; None if there is none."""
        now = self.sweep()
        with self._database.session() as session:
            action = session.scalar(select(DeviceAction).where(
                DeviceAction.device_id == device_id, DeviceAction.state == ActionState.APPROVED,
                DeviceAction.expires_at > now).order_by(DeviceAction.created_at)
                .limit(1).with_for_update(skip_locked=True))
            if action is not None:
                _transition(action, ActionState.RUNNING, now)
                audit.record(session, device, "action.started", "success", device_id=device_id,
                             action_id=action.id)
            session.execute(update(Device).where(Device.id == device_id).values(last_seen_at=now))
        return action

    def report(self, device: Actor, device_id: uuid.UUID, action_id: uuid.UUID,
               outcome: Literal["succeeded", "failed"], result: Optional[dict[str, Any]],
               error_code: Optional[str]) -> DeviceAction:
        now = self.sweep()
        with self._database.session() as session:
            action = session.get(DeviceAction, action_id, with_for_update=True)
            if action is None or action.device_id != device_id:   # another device's action: not found
                raise NotFoundError("Action not found.")
            if outcome == "succeeded":
                spec = ACTIONS[action.action_type]
                try:
                    checked = spec.result.model_validate(result or {})
                except ValidationError:
                    raise ServiceError("The result does not match this action type.", status=422,
                                       code="invalid_result") from None
                _transition(action, ActionState.SUCCEEDED, now)
                action.result = checked.model_dump(mode="json", exclude_none=True)
            else:
                _transition(action, ActionState.FAILED, now)
                action.error_code = error_code or "failed"
            audit.record(session, device, f"action.{outcome}", "success", device_id=device_id,
                         action_id=action.id, details={} if outcome == "succeeded"
                         else {"error_code": action.error_code})
            session.execute(update(Device).where(Device.id == device_id).values(last_seen_at=now))
        return action

    # ---------- helpers ----------

    def _decide(self, actor: Actor, action_id: uuid.UUID, target: ActionState, event: str) -> DeviceAction:
        now = self.sweep()
        with self._database.session() as session:
            action = self._locked(session, action_id)
            if action.state != ActionState.AWAITING_APPROVAL:
                raise InvalidTransitionError(action.state, target)
            _transition(action, target, now)
            action.decided_at, action.decided_by = now, actor.label
            audit.record(session, actor, event, "success", device_id=action.device_id, action_id=action.id)
        return action

    def _locked(self, session: Session, action_id: uuid.UUID) -> DeviceAction:
        action = session.get(DeviceAction, action_id, with_for_update=True)
        if action is None:
            raise NotFoundError("Action not found.")
        return action

    def _known(self, session: Session, action_id: uuid.UUID) -> Optional[uuid.UUID]:
        return action_id if session.get(DeviceAction, action_id) is not None else None

    def _by_key(self, session: Session, requested_by: str, key: str) -> Optional[DeviceAction]:
        return session.scalar(select(DeviceAction).where(
            DeviceAction.requested_by == requested_by, DeviceAction.idempotency_key == key))

    def _replay(self, existing: DeviceAction, digest: bytes) -> Requested:
        if existing.request_digest != digest:
            raise IdempotencyConflictError()
        return Requested(action=existing, replayed=True)

    def sweep(self) -> datetime:
        """Ends overdue actions in a transaction of its own (a refusal later in
        the caller's transaction cannot roll it back); returns now."""
        now = self._clock()
        with self._database.session() as session:
            self._expire(session, now)
        return now

    def _expire(self, session: Session, now: datetime) -> None:
        """Ends actions that missed their start or run deadlines (rows others hold are skipped)."""
        unstarted = session.scalars(select(DeviceAction).where(
            DeviceAction.state.in_((ActionState.AWAITING_APPROVAL, ActionState.APPROVED)),
            DeviceAction.expires_at <= now).with_for_update(skip_locked=True))
        for action in unstarted:
            _transition(action, ActionState.EXPIRED, now)
            audit.record(session, audit.SYSTEM, "action.expired", "success", device_id=action.device_id,
                         action_id=action.id)
        overdue = session.scalars(select(DeviceAction).where(
            DeviceAction.state == ActionState.RUNNING,
            DeviceAction.run_deadline_at <= now).with_for_update(skip_locked=True))
        for action in overdue:
            _transition(action, ActionState.FAILED, now)
            action.error_code = "timed_out"
            audit.record(session, audit.SYSTEM, "action.failed", "success", device_id=action.device_id,
                         action_id=action.id, details={"error_code": "timed_out"})
