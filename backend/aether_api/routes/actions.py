"""Device actions (localhost only).

Owner (session cookie; CSRF token for writes):

    GET  /api/v1/actions/types               the allowlist (and planned types, marked unavailable)
    GET  /api/v1/actions                     actions, newest first
    GET  /api/v1/actions/{action_id}         one action with its audit trail
    POST /api/v1/actions                     request one (Idempotency-Key header required)
    POST /api/v1/actions/{action_id}/approve sensitive actions; re-enter the password
    POST /api/v1/actions/{action_id}/reject
    POST /api/v1/actions/{action_id}/cancel  only before it starts

Device agents (device credential, not browsers):

    POST /api/v1/devices/self/actions/next                take the oldest approved action (204: none)
    POST /api/v1/devices/self/actions/{action_id}/result  report its outcome
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Annotated, Any, Optional

from fastapi import APIRouter, Body, Depends, Header, Query, Request, Response

from ..account_models import (
    ActionApproveRequest,
    ActionCreatedResponse,
    ActionDetailResponse,
    ActionListResponse,
    ActionModel,
    ActionResultRequest,
    ActionTypeModel,
    ActionTypesResponse,
    AuditEventModel,
    DeviceActionModel,
)
from ..actions import ACTIONS, IDEMPOTENCY_KEY_PATTERN, PLANNED_ACTIONS, ActionRequest, ActionService
from ..auth import AuthService, SessionInfo
from ..db_models import ActionState, AuditEvent, DeviceAction
from ..devices import DevicePrincipal
from ..errors import ServiceError
from ..models import ErrorResponse
from ..telemetry import format_utc
from .access import client_host, device, owner

router = APIRouter(prefix="/actions", tags=["actions"])
device_router = APIRouter(prefix="/devices/self/actions", tags=["actions"])

_ERRORS = {401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}, 404: {"model": ErrorResponse},
           409: {"model": ErrorResponse}, 422: {"model": ErrorResponse}, 429: {"model": ErrorResponse}}
_KEY = re.compile(IDEMPOTENCY_KEY_PATTERN)


def get_action_service(request: Request) -> ActionService:
    return request.app.state.action_service  # type: ignore[no-any-return]


Service = Annotated[ActionService, Depends(get_action_service)]


def _utc(value: Optional[datetime]) -> Optional[str]:
    return None if value is None else format_utc(value)


def to_action_model(row: DeviceAction) -> ActionModel:
    return ActionModel(
        id=row.id, device_id=row.device_id, type=row.action_type, payload=row.payload,
        sensitive=row.sensitive, state=row.state, requested_by=row.requested_by,  # type: ignore[arg-type]
        created_at_utc=format_utc(row.created_at), expires_at_utc=format_utc(row.expires_at),
        decided_at_utc=_utc(row.decided_at), decided_by=row.decided_by, started_at_utc=_utc(row.started_at),
        run_deadline_at_utc=_utc(row.run_deadline_at), finished_at_utc=_utc(row.finished_at),
        result=row.result, error_code=row.error_code)


def to_audit_model(row: AuditEvent) -> AuditEventModel:
    actor = f"{row.actor_type}:{row.actor_id}" if row.actor_id else row.actor_type
    return AuditEventModel(id=row.id, occurred_at_utc=format_utc(row.occurred_at), actor=actor,
                           event=row.event, outcome=row.outcome, details=row.details)  # type: ignore[arg-type]


@router.get("/types", response_model=ActionTypesResponse, summary="Allowed action types",
            responses=_ERRORS)
def action_types(_: Annotated[SessionInfo, Depends(owner("actions:read"))]) -> ActionTypesResponse:
    items = [ActionTypeModel(type=spec.type, title=spec.title, description=spec.description, available=True,
                             sensitive=spec.sensitive, payload_schema=spec.payload.model_json_schema())
             for spec in ACTIONS.values()]
    items += [ActionTypeModel(type=name, title=title, description="Coming later; not available.",
                              available=False, sensitive=None, payload_schema=None)
              for name, title in PLANNED_ACTIONS.items()]
    return ActionTypesResponse(items=items)


@router.get("", response_model=ActionListResponse, summary="Actions, newest first", responses=_ERRORS)
def list_actions(_: Annotated[SessionInfo, Depends(owner("actions:read"))], service: Service,
                 state: Annotated[Optional[ActionState], Query()] = None,
                 device_id: Annotated[Optional[uuid.UUID], Query()] = None,
                 limit: Annotated[int, Query(ge=1, le=100)] = 50,
                 offset: Annotated[int, Query(ge=0, le=100_000)] = 0) -> ActionListResponse:
    page = service.list(state=state.value if state else None, device_id=device_id, limit=limit, offset=offset)
    return ActionListResponse(items=[to_action_model(row) for row in page.items], total=page.total,
                              limit=limit, offset=offset)


@router.get("/{action_id}", response_model=ActionDetailResponse, summary="One action and its audit trail",
            responses=_ERRORS)
def get_action(action_id: uuid.UUID, _: Annotated[SessionInfo, Depends(owner("actions:read"))],
               service: Service) -> ActionDetailResponse:
    action, events = service.get(action_id)
    return ActionDetailResponse(action=to_action_model(action), audit=[to_audit_model(e) for e in events])


@router.post("", status_code=201, response_model=ActionCreatedResponse,
             summary="Request an action (Idempotency-Key header required)", responses=_ERRORS)
def request_action(body: Annotated[ActionRequest, Body()], response: Response,
                   info: Annotated[SessionInfo, Depends(owner("actions:request"))], service: Service,
                   idempotency_key: Annotated[Optional[str], Header(alias="Idempotency-Key")] = None,
                   ) -> ActionCreatedResponse:
    if idempotency_key is None or not _KEY.fullmatch(idempotency_key):
        raise ServiceError("Send an Idempotency-Key header of 16-64 letters, digits, '-' or '_'.",
                           status=422, code="idempotency_key_required")
    created = service.request(info.actor, info.scopes, body, idempotency_key)
    if created.replayed:
        response.status_code = 200
    return ActionCreatedResponse(action=to_action_model(created.action), replayed=created.replayed)


@router.post("/{action_id}/approve", response_model=ActionModel,
             summary="Approve a sensitive action (re-enter the password)", responses=_ERRORS)
def approve_action(action_id: uuid.UUID, body: ActionApproveRequest, request: Request,
                   info: Annotated[SessionInfo, Depends(owner("actions:approve"))], service: Service) -> ActionModel:
    auth: AuthService = request.app.state.auth_service
    ok = auth.verify_owner_password(info, body.password, client_host(request))
    return to_action_model(service.approve(info.actor, action_id, ok))


@router.post("/{action_id}/reject", response_model=ActionModel, summary="Reject a sensitive action",
             responses=_ERRORS)
def reject_action(action_id: uuid.UUID, info: Annotated[SessionInfo, Depends(owner("actions:approve"))],
                  service: Service) -> ActionModel:
    return to_action_model(service.reject(info.actor, action_id))


@router.post("/{action_id}/cancel", response_model=ActionModel,
             summary="Cancel an action that has not started", responses=_ERRORS)
def cancel_action(action_id: uuid.UUID, info: Annotated[SessionInfo, Depends(owner("actions:request"))],
                  service: Service) -> ActionModel:
    return to_action_model(service.cancel(info.actor, action_id))


# ---------- device agents ----------


@device_router.post("/next", response_model=DeviceActionModel,
                    summary="Device agent: take the oldest approved action",
                    responses={204: {"description": "nothing to do"}, **_ERRORS})
def take_next(principal: Annotated[DevicePrincipal, Depends(device("actions:execute"))],
              service: Service) -> Any:
    action = service.take_next(principal.actor, principal.device_id)
    if action is None:
        return Response(status_code=204)
    assert action.run_deadline_at is not None
    return DeviceActionModel(id=action.id, type=action.action_type, payload=action.payload,
                             run_deadline_at_utc=format_utc(action.run_deadline_at))


@device_router.post("/{action_id}/result", response_model=ActionModel,
                    summary="Device agent: report how an action ended", responses=_ERRORS)
def report_result(action_id: uuid.UUID, body: ActionResultRequest,
                  principal: Annotated[DevicePrincipal, Depends(device("actions:execute"))],
                  service: Service) -> ActionModel:
    succeeded = body.outcome == "succeeded"
    if succeeded != (body.result is not None) or succeeded == (body.error_code is not None):
        raise ServiceError("Send a result when succeeded, an error_code when failed.", status=422,
                           code="invalid_result")
    return to_action_model(service.report(principal.actor, principal.device_id, action_id, body.outcome,
                                          body.result, body.error_code))
