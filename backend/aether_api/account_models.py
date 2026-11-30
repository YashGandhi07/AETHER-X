"""Request and response models for accounts, devices and actions (Section 5).

Responses never contain password hashes, credential digests or any secret
except the one-time values their creator must receive: the pairing code (to
the owner, once) and the device credential and confirmation code (to the
claiming device, once).
"""

from __future__ import annotations

import uuid
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from .db_models import DEVICE_PLATFORMS


class _Response(BaseModel):
    model_config = ConfigDict(frozen=True)


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


Platform = Literal["macos", "windows", "linux"]
if set(Platform.__args__) != set(DEVICE_PLATFORMS):  # type: ignore[attr-defined]
    raise RuntimeError("Platform is out of sync with db_models.DEVICE_PLATFORMS")

# ---------- auth ----------


class LoginRequest(_Request):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1024)


class UnlockRequest(_Request):
    password: str = Field(min_length=1, max_length=1024, description="the owner's password, re-entered")


class SessionResponse(_Response):
    owner_initialized: bool = Field(description="false until create-owner has been run on the server")
    authenticated: bool
    username: Optional[str] = None
    expires_at_utc: Optional[str] = Field(
        default=None, description="when the session ends unless used again (idle or absolute limit)")
    absolute_expires_at_utc: Optional[str] = None
    csrf_token: Optional[str] = Field(
        default=None, description="only in the login and unlock responses (never from GET /auth/session); "
                                  "keep it in memory and send it as X-CSRF-Token on every state-changing request")


class SessionsRevokedResponse(_Response):
    sessions_ended: int


# ---------- devices ----------


class PairingCreateRequest(_Request):
    name: str = Field(min_length=1, max_length=64, pattern=r"^[^\x00-\x1f\x7f]+$")
    platform: Platform


class PairingModel(_Response):
    id: uuid.UUID
    name: str
    platform: Platform
    state: Literal["awaiting_device", "awaiting_approval", "approved", "rejected", "expired", "cancelled"]
    created_at_utc: str
    code_expires_at_utc: str
    claimed_at_utc: Optional[str]
    approval_expires_at_utc: Optional[str]
    confirmation_attempts_left: int
    device_id: Optional[uuid.UUID]


class PairingCreatedResponse(_Response):
    pairing: PairingModel
    pairing_code: str = Field(description="shown once; enter it in the device's agent")


class PairingListResponse(_Response):
    items: list[PairingModel]


class PairingApproveRequest(_Request):
    confirmation_code: str = Field(pattern=r"^\s*[0-9]{6}\s*$")


class PairingClaimRequest(_Request):
    pairing_code: str = Field(min_length=12, max_length=32)


class PairingClaimResponse(_Response):
    device_id: uuid.UUID
    credential: str = Field(description="store securely on the device; shown once; not valid until approved")
    confirmation_code: str = Field(description="display it; the owner types it to approve this device")
    approval_expires_at_utc: str


class ConnectivityModel(_Response):
    status: Literal["online", "offline", "not_applicable"] = Field(
        description="online: authenticated contact within window_s. offline: no recent contact; "
                    "the device's power state is unknown. not_applicable: not paired.")
    last_verified_contact_utc: Optional[str]
    window_s: int


class ReportedStateModel(_Response):
    """What the device last said about itself. Reported, not verified."""

    reported_at_utc: str
    agent_version: Optional[str] = None
    uptime_s: Optional[float] = None
    monitoring: Optional[Literal["active", "paused"]] = None


class DeviceModel(_Response):
    id: uuid.UUID
    name: str
    platform: Platform
    registration: Literal["pending", "paired", "revoked"]
    status: Literal["pending", "online", "offline", "revoked"]
    connectivity: ConnectivityModel
    last_reported: Optional[ReportedStateModel]
    created_at_utc: str
    paired_at_utc: Optional[str]
    revoked_at_utc: Optional[str]
    revoked_reason: Optional[str]


class DeviceListResponse(_Response):
    items: list[DeviceModel]


class HeartbeatRequest(_Request):
    agent_version: str = Field(pattern=r"^[0-9A-Za-z.+-]{1,32}$")
    uptime_s: Optional[float] = Field(default=None, ge=0, le=10 ** 9)
    monitoring: Optional[Literal["active", "paused"]] = None


# ---------- actions ----------


class ActionTypeModel(_Response):
    type: str
    title: str
    description: str
    available: bool
    sensitive: Optional[bool] = Field(description="needs the owner's approval with the password")
    payload_schema: Optional[dict[str, Any]]


class ActionTypesResponse(_Response):
    items: list[ActionTypeModel]


class ActionModel(_Response):
    id: uuid.UUID
    device_id: uuid.UUID
    type: str
    payload: dict[str, Any]
    sensitive: bool
    state: Literal["requested", "awaiting_approval", "approved", "rejected", "running", "succeeded",
                   "failed", "cancelled", "expired"]
    requested_by: str
    created_at_utc: str
    expires_at_utc: str
    decided_at_utc: Optional[str]
    decided_by: Optional[str]
    started_at_utc: Optional[str]
    run_deadline_at_utc: Optional[str]
    finished_at_utc: Optional[str]
    result: Optional[dict[str, Any]]
    error_code: Optional[str]


class ActionCreatedResponse(_Response):
    action: ActionModel
    replayed: bool = Field(description="true when this Idempotency-Key was already used for this request")


class AuditEventModel(_Response):
    id: int
    occurred_at_utc: str
    actor: str
    event: str
    outcome: Literal["success", "denied", "failure"]
    details: dict[str, Any]


class ActionDetailResponse(_Response):
    action: ActionModel
    audit: list[AuditEventModel]


class ActionListResponse(_Response):
    items: list[ActionModel]
    total: int
    limit: int
    offset: int


class ActionApproveRequest(_Request):
    password: str = Field(min_length=1, max_length=1024, description="the owner's password, re-entered")


class ActionResultRequest(_Request):
    outcome: Literal["succeeded", "failed"]
    result: Optional[dict[str, Any]] = None
    error_code: Optional[str] = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,39}$")


class DeviceActionModel(_Response):
    """What a device receives when it takes an action."""

    id: uuid.UUID
    type: str
    payload: dict[str, Any]
    run_deadline_at_utc: str
