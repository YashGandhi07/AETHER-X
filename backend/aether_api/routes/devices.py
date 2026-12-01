"""Registered devices and pairing (localhost only).

Owner (session cookie; CSRF token for writes):

    GET  /api/v1/devices                                   registered devices and their status
    GET  /api/v1/devices/{device_id}                       one device
    POST /api/v1/devices/{device_id}/revoke                destroy its credential
    GET  /api/v1/devices/pairings                          open pairings
    POST /api/v1/devices/pairings                          start one; returns the code ONCE
    POST /api/v1/devices/pairings/{pairing_id}/approve     with the code the device displays
    POST /api/v1/devices/pairings/{pairing_id}/reject      reject or cancel

Device agents (not browsers):

    POST /api/v1/devices/pair/claim          exchange a pairing code for a (pending) credential
    POST /api/v1/devices/self/heartbeat      authenticated contact + self-reported hardware and state
    POST /api/v1/devices/self/goodbye        the agent is stopping cleanly
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, Request

from ..account_models import (
    ConnectivityModel,
    DeviceListResponse,
    DeviceModel,
    GoodbyeRequest,
    HeartbeatRequest,
    PairingApproveRequest,
    PairingClaimRequest,
    PairingClaimResponse,
    PairingCreatedResponse,
    PairingCreateRequest,
    PairingListResponse,
    PairingModel,
    ReportedStateModel,
)
from ..auth import SessionInfo
from ..db_models import Device, DevicePairing, DeviceState
from ..devices import (
    MAX_CONFIRMATION_ATTEMPTS,
    ONLINE_WINDOW_S,
    STALE_AFTER_S,
    DevicePrincipal,
    DeviceService,
    connectivity,
)
from ..models import ErrorResponse
from ..telemetry import format_utc
from .access import client_host, device, owner, require_device_client

router = APIRouter(prefix="/devices", tags=["devices"])

_OWNER_ERRORS = {401: {"model": ErrorResponse}, 403: {"model": ErrorResponse},
                 404: {"model": ErrorResponse}, 409: {"model": ErrorResponse},
                 422: {"model": ErrorResponse}}


def get_device_service(request: Request) -> DeviceService:
    return request.app.state.device_service  # type: ignore[no-any-return]


Service = Annotated[DeviceService, Depends(get_device_service)]


def _utc(value: Optional[datetime]) -> Optional[str]:
    return None if value is None else format_utc(value)


def to_device_model(row: Device, now: datetime) -> DeviceModel:
    link, reason = connectivity(row, now)
    status = {DeviceState.PENDING: "pending", DeviceState.REVOKED: "revoked"}.get(
        DeviceState(row.state), link)
    reported = None
    if row.last_report is not None and row.last_report_at is not None:
        reported = ReportedStateModel(reported_at_utc=format_utc(row.last_report_at), **row.last_report)
    return DeviceModel(
        id=row.id, name=row.name, platform=row.platform, registration=row.state,  # type: ignore[arg-type]
        status=status,  # type: ignore[arg-type]
        connectivity=ConnectivityModel(status=link, reason=reason,
                                       last_verified_contact_utc=_utc(row.last_seen_at),
                                       agent_stopped_at_utc=_utc(row.agent_stopped_at),
                                       window_s=ONLINE_WINDOW_S, stale_after_s=STALE_AFTER_S),
        last_reported=reported, created_at_utc=format_utc(row.created_at),
        paired_at_utc=_utc(row.paired_at), revoked_at_utc=_utc(row.revoked_at),
        revoked_reason=row.revoked_reason)


def to_pairing_model(row: DevicePairing) -> PairingModel:
    return PairingModel(
        id=row.id, name=row.name, platform=row.platform, state=row.state,  # type: ignore[arg-type]
        created_at_utc=format_utc(row.created_at), code_expires_at_utc=format_utc(row.code_expires_at),
        claimed_at_utc=_utc(row.claimed_at), approval_expires_at_utc=_utc(row.approval_expires_at),
        confirmation_attempts_left=MAX_CONFIRMATION_ATTEMPTS - row.failed_confirmations,
        device_id=row.device_id)


# ---------- owner ----------


@router.get("", response_model=DeviceListResponse, summary="Registered devices", responses=_OWNER_ERRORS)
def list_devices(_: Annotated[SessionInfo, Depends(owner("devices:read"))],
                 service: Service) -> DeviceListResponse:
    now = service.now()
    return DeviceListResponse(items=[to_device_model(row, now) for row in service.list_devices()])


@router.get("/pairings", response_model=PairingListResponse, summary="Open pairings",
            responses=_OWNER_ERRORS)
def list_pairings(_: Annotated[SessionInfo, Depends(owner("devices:read"))],
                  service: Service) -> PairingListResponse:
    return PairingListResponse(items=[to_pairing_model(row) for row in service.list_open_pairings()])


@router.post("/pairings", status_code=201, response_model=PairingCreatedResponse,
             summary="Start pairing a device; the code is shown once", responses=_OWNER_ERRORS)
def create_pairing(body: PairingCreateRequest,
                   info: Annotated[SessionInfo, Depends(owner("devices:manage"))],
                   service: Service) -> PairingCreatedResponse:
    created = service.create_pairing(info.actor, body.name.strip(), body.platform)
    return PairingCreatedResponse(pairing=to_pairing_model(created.pairing), pairing_code=created.code)


@router.post("/pairings/{pairing_id}/approve", response_model=DeviceModel,
             summary="Approve a claimed pairing with the code the device shows", responses=_OWNER_ERRORS)
def approve_pairing(pairing_id: uuid.UUID, body: PairingApproveRequest,
                    info: Annotated[SessionInfo, Depends(owner("devices:manage"))],
                    service: Service) -> DeviceModel:
    return to_device_model(service.approve(info.actor, pairing_id, body.confirmation_code), service.now())


@router.post("/pairings/{pairing_id}/reject", response_model=PairingModel,
             summary="Reject a claimed pairing or cancel an unclaimed one", responses=_OWNER_ERRORS)
def reject_pairing(pairing_id: uuid.UUID, info: Annotated[SessionInfo, Depends(owner("devices:manage"))],
                   service: Service) -> PairingModel:
    return to_pairing_model(service.reject(info.actor, pairing_id))


@router.get("/{device_id:uuid}", response_model=DeviceModel, summary="One device", responses=_OWNER_ERRORS)
def get_device(device_id: uuid.UUID, _: Annotated[SessionInfo, Depends(owner("devices:read"))],
               service: Service) -> DeviceModel:
    return to_device_model(service.get_device(device_id), service.now())


@router.post("/{device_id:uuid}/revoke", response_model=DeviceModel,
             summary="Revoke a device: its credential stops working at once", responses=_OWNER_ERRORS)
def revoke_device(device_id: uuid.UUID, info: Annotated[SessionInfo, Depends(owner("devices:manage"))],
                  service: Service) -> DeviceModel:
    return to_device_model(service.revoke(info.actor, device_id), service.now())


# ---------- device agents ----------


@router.post("/pair/claim", status_code=201, response_model=PairingClaimResponse,
             summary="Device agent: exchange a pairing code for a credential (pending approval)",
             dependencies=[Depends(require_device_client)],
             responses={400: {"model": ErrorResponse}, 403: {"model": ErrorResponse},
                        422: {"model": ErrorResponse}, 429: {"model": ErrorResponse}})
def claim_pairing(body: PairingClaimRequest, request: Request, service: Service) -> PairingClaimResponse:
    claim = service.claim(body.pairing_code, client_host(request))
    return PairingClaimResponse(device_id=claim.device_id, credential=claim.credential,
                                confirmation_code=claim.confirmation_code,
                                approval_expires_at_utc=format_utc(claim.approval_expires_at))


@router.post("/self/heartbeat", response_model=DeviceModel,
             summary="Device agent: report in (authenticated contact + self-reported state)",
             responses={400: {"model": ErrorResponse}, 401: {"model": ErrorResponse},
                        403: {"model": ErrorResponse}, 409: {"model": ErrorResponse},
                        422: {"model": ErrorResponse}, 429: {"model": ErrorResponse}})
def heartbeat(body: HeartbeatRequest, principal: Annotated[DevicePrincipal, Depends(device("device:report"))],
              service: Service) -> DeviceModel:
    report = body.model_dump(mode="json", exclude_none=True, exclude={"seq", "sent_at_utc"})
    row = service.heartbeat(principal, body.seq, body.sent_at_utc, body.hardware.os_family, report)
    return to_device_model(row, service.now())


@router.post("/self/goodbye", response_model=DeviceModel,
             summary="Device agent: say it is stopping, so it shows as offline at once",
             responses={400: {"model": ErrorResponse}, 401: {"model": ErrorResponse},
                        403: {"model": ErrorResponse}, 409: {"model": ErrorResponse},
                        422: {"model": ErrorResponse}})
def goodbye(body: GoodbyeRequest, principal: Annotated[DevicePrincipal, Depends(device("device:report"))],
            service: Service) -> DeviceModel:
    return to_device_model(service.goodbye(principal, body.seq, body.sent_at_utc), service.now())
