"""Request and response models for accounts, devices and actions (Section 5).

Responses never contain password hashes, credential digests or any secret
except the one-time values their creator must receive: the pairing code (to
the owner, once) and the device credential and confirmation code (to the
claiming device, once).
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal, Optional

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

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
    status: Literal["online", "stale", "offline", "not_applicable"] = Field(
        description="online: authenticated contact within window_s. stale: the last contact is older "
                    "than that but within stale_after_s (heartbeats missed; it may be reconnecting). "
                    "offline: no contact for longer, never connected, or the agent said it stopped; "
                    "the device's power state is unknown. not_applicable: not paired.")
    reason: Optional[Literal["agent_stopped", "no_recent_contact", "never_connected"]] = None
    last_verified_contact_utc: Optional[str]
    agent_stopped_at_utc: Optional[str] = None
    window_s: int
    stale_after_s: int


# Capabilities an agent may report. Only what the agent can actually do or
# measure today; anything else (power control, desktop) is rejected, not shown.
AGENT_CAPABILITIES = ("telemetry.cpu", "telemetry.memory", "telemetry.uptime", "telemetry.gpu", "heartbeat")
Capability = Literal["telemetry.cpu", "telemetry.memory", "telemetry.uptime", "telemetry.gpu", "heartbeat"]
MAX_GPUS = 8
_PRINTABLE = r"^[^\x00-\x1f\x7f]+$"


class HardwareReport(_Request):
    """Hardware and OS facts read by the agent on the device. A field the agent
    could not read is omitted (null), never guessed. GPUs are reported
    separately, with each heartbeat (``GpuReport``)."""

    os_family: Platform
    os_version: str = Field(min_length=1, max_length=64, pattern=_PRINTABLE)
    architecture: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,32}$")
    cpu_model: Optional[str] = Field(default=None, min_length=1, max_length=128, pattern=_PRINTABLE)
    cpu_logical_count: Optional[int] = Field(default=None, ge=1, le=4096)
    cpu_physical_count: Optional[int] = Field(default=None, ge=1, le=4096)
    memory_total_bytes: Optional[int] = Field(default=None, ge=1, le=2 ** 50)


class GpuReport(_Request):
    """One NVIDIA GPU as its driver reported it. Every reading is optional: a
    driver that does not provide one (common for power on laptops) omits it."""

    vendor: Literal["nvidia"]
    name: str = Field(min_length=1, max_length=128, pattern=_PRINTABLE)
    memory_total_bytes: Optional[int] = Field(default=None, ge=1, le=2 ** 50)
    memory_free_bytes: Optional[int] = Field(default=None, ge=0, le=2 ** 50)
    utilization_percent: Optional[float] = Field(default=None, ge=0, le=100)
    temperature_c: Optional[float] = Field(default=None, ge=-40, le=150)
    power_draw_w: Optional[float] = Field(default=None, ge=0, le=2000)

    @model_validator(mode="after")
    def _free_within_total(self) -> "GpuReport":
        if None not in (self.memory_total_bytes, self.memory_free_bytes) and \
                self.memory_free_bytes > self.memory_total_bytes:  # type: ignore[operator]
            raise ValueError("memory_free_bytes cannot exceed memory_total_bytes")
        return self


class ReportedStateModel(_Response):
    """What the device last said about itself. Reported, not verified."""

    reported_at_utc: str
    agent_version: Optional[str] = None
    uptime_s: Optional[float] = None
    monitoring: Optional[Literal["active", "paused"]] = None
    interval_s: Optional[int] = None
    cpu_utilization_percent: Optional[float] = None
    memory_utilization_percent: Optional[float] = None
    hardware: Optional[HardwareReport] = None
    gpus: Optional[list[GpuReport]] = None
    capabilities: Optional[list[str]] = None


class DeviceModel(_Response):
    id: uuid.UUID
    name: str
    platform: Platform
    registration: Literal["pending", "paired", "revoked"]
    status: Literal["pending", "online", "stale", "offline", "revoked"]
    connectivity: ConnectivityModel
    last_reported: Optional[ReportedStateModel]
    created_at_utc: str
    paired_at_utc: Optional[str]
    revoked_at_utc: Optional[str]
    revoked_reason: Optional[str]


class DeviceListResponse(_Response):
    items: list[DeviceModel]


class _Sequenced(_Request):
    # Strictly increasing per device: a replayed or reordered message is refused.
    seq: int = Field(ge=1, le=2 ** 62)
    # When the agent sent it; refused if more than MAX_CLOCK_SKEW_S from the server's clock.
    sent_at_utc: Annotated[AwareDatetime, Field(strict=False)]


class HeartbeatRequest(_Sequenced):
    agent_version: str = Field(pattern=r"^[0-9A-Za-z.+-]{1,32}$")
    interval_s: int = Field(ge=15, le=300, description="the agent's heartbeat interval")
    uptime_s: Optional[float] = Field(default=None, ge=0, le=10 ** 9)
    monitoring: Optional[Literal["active", "paused"]] = None
    cpu_utilization_percent: Optional[float] = Field(default=None, ge=0, le=100)
    memory_utilization_percent: Optional[float] = Field(default=None, ge=0, le=100)
    hardware: HardwareReport
    gpus: Optional[list[GpuReport]] = Field(default=None, min_length=1, max_length=MAX_GPUS)
    capabilities: list[Capability] = Field(max_length=len(AGENT_CAPABILITIES))

    @field_validator("capabilities")
    @classmethod
    def _unique(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("capabilities must not repeat")
        return value

    @model_validator(mode="after")
    def _gpu_capability_matches(self) -> "HeartbeatRequest":
        if ("telemetry.gpu" in self.capabilities) != bool(self.gpus):
            raise ValueError("telemetry.gpu must be reported exactly when GPU readings are sent")
        return self


class GoodbyeRequest(_Sequenced):
    """Sent by an agent that is stopping cleanly."""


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
