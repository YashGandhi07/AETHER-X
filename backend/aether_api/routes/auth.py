"""Owner sign-in (localhost only):

    GET  /api/v1/auth/session               whether an owner exists, whether signed in, CSRF token
    POST /api/v1/auth/login                 sign in; sets the HttpOnly session cookie
    POST /api/v1/auth/logout                end this session
    POST /api/v1/auth/sessions/revoke-all   end every session (sign out everywhere)

There is no endpoint that creates an account: run
``python -m aether_api.manage create-owner`` on this machine.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from ..account_models import LoginRequest, SessionResponse, SessionsRevokedResponse
from ..auth import SESSION_COOKIE, SESSION_COOKIE_PATH, AuthService, SessionInfo, csrf_token_for
from ..models import ErrorResponse
from ..telemetry import format_utc
from .access import client_host, current_session, owner, require_local_origin

router = APIRouter(prefix="/auth", tags=["auth"])


def get_auth_service(request: Request) -> AuthService:
    return request.app.state.auth_service  # type: ignore[no-any-return]


def _session_response(info: SessionInfo, csrf_token: str) -> SessionResponse:
    return SessionResponse(owner_initialized=True, authenticated=True, username=info.username,
                           expires_at_utc=format_utc(info.expires_at),
                           absolute_expires_at_utc=format_utc(info.absolute_expires_at),
                           csrf_token=csrf_token)


def _clear_cookie(response: Response, request: Request) -> None:
    settings = request.app.state.settings
    response.delete_cookie(SESSION_COOKIE, path=SESSION_COOKIE_PATH, httponly=True, samesite="strict",
                           secure=settings.session_cookie_secure)


@router.get("/session", response_model=SessionResponse,
            summary="Sign-in state (localhost only)",
            dependencies=[Depends(require_local_origin)],
            responses={403: {"model": ErrorResponse}, 503: {"model": ErrorResponse}})
def get_session(request: Request, response: Response,
                auth: Annotated[AuthService, Depends(get_auth_service)]) -> SessionResponse:
    response.headers["Cache-Control"] = "no-store"
    info = current_session(request)
    if info is None:
        if request.cookies.get(SESSION_COOKIE):
            _clear_cookie(response, request)   # expired or revoked: drop the stale cookie
        return SessionResponse(owner_initialized=auth.owner_exists(), authenticated=False)
    return _session_response(info, csrf_token_for(request.cookies[SESSION_COOKIE]))


@router.post("/login", response_model=SessionResponse,
             summary="Sign in as the owner (localhost only)",
             dependencies=[Depends(require_local_origin)],
             responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse},
                        422: {"model": ErrorResponse}, 429: {"model": ErrorResponse}})
def login(body: LoginRequest, request: Request, response: Response,
          auth: Annotated[AuthService, Depends(get_auth_service)]) -> SessionResponse:
    created = auth.login(body.username, body.password, client_host(request))
    settings = request.app.state.settings
    response.headers["Cache-Control"] = "no-store"
    response.set_cookie(SESSION_COOKIE, created.token, max_age=settings.session_max_age_s,
                        path=SESSION_COOKIE_PATH, httponly=True, samesite="strict",
                        secure=settings.session_cookie_secure)
    return _session_response(created.info, created.csrf_token)


@router.post("/logout", status_code=204, summary="End this session",
             responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}})
def logout(request: Request, info: Annotated[SessionInfo, Depends(owner("sessions:manage"))],
           auth: Annotated[AuthService, Depends(get_auth_service)]) -> Response:
    auth.logout(info)
    response = Response(status_code=204)
    _clear_cookie(response, request)
    return response


@router.post("/sessions/revoke-all", response_model=SessionsRevokedResponse,
             summary="End every owner session, including this one",
             responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}})
def revoke_all(request: Request, response: Response,
               info: Annotated[SessionInfo, Depends(owner("sessions:manage"))],
               auth: Annotated[AuthService, Depends(get_auth_service)]) -> SessionsRevokedResponse:
    ended = auth.revoke_all(info.actor)
    _clear_cookie(response, request)
    return SessionsRevokedResponse(sessions_ended=ended)
