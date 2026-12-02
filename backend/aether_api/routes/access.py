"""Who may call what. Every endpoint is localhost-only for now.

Trust boundaries:

* Network: only loopback clients are served (``local_only``), enforced for
  the whole app by ``network.NetworkPolicy`` and again by these checks.
* Browser origin: a request carrying an Origin outside AETHER_CORS_ORIGINS
  is refused (``origin_not_allowed``): a page on another site could
  otherwise make the owner's browser call localhost.
* Browser writes: a POST without a body or custom headers is a CORS "simple
  request" that browsers send without a preflight, so the origin list alone
  does not stop a page on an allowed origin. Browser requests that change
  state (they always carry Origin or Sec-Fetch-Site) therefore need a
  signed-in owner session AND its CSRF token (``X-CSRF-Token``), which also
  forces a preflight. The token is handed out only in exchange for the
  password (login, unlock), never by a plain read, so another app served on
  the dashboard's origin cannot obtain it from a signed-in browser.
* Owner endpoints (accounts, devices, actions) always need the session
  cookie, plus the CSRF token for writes, whatever the client.
* Device endpoints need a device credential (``Authorization: Bearer``) and
  refuse browsers: device agents are programs, never web pages.
* Command-line clients on this machine (no Origin) may read the local
  endpoints freely, but every write (running a benchmark, recording or
  resuming telemetry) needs the local operator token (``local_token``):
  loopback alone admits other user accounts on this computer too. The one
  exception is ``TOKEN_EXEMPT``, the emergency stop, which must never depend
  on credentials.
"""

from __future__ import annotations

from typing import Callable, Optional

from fastapi import Request

from .. import local_token
from ..auth import CSRF_HEADER, SESSION_COOKIE, AuthService, SessionInfo, csrf_matches
from ..devices import DeviceAuthenticationError, DevicePrincipal, DeviceService
from ..errors import AccessDeniedError, AuthenticationRequiredError
from ..network import is_loopback

_READ_METHODS = frozenset({"GET", "HEAD"})

# Command-line writes that need no local token: only actions that make the
# system do less. Checked against the real route table by the tests.
TOKEN_EXEMPT = frozenset({("POST", "/api/v1/telemetry/stop")})


def client_host(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def is_browser(request: Request) -> bool:
    return "origin" in request.headers or "sec-fetch-site" in request.headers


def require_local_origin(request: Request) -> None:
    """Loopback client and, if a browser says where it comes from, an allowed origin."""
    if not is_loopback(request.client.host if request.client else None):
        raise AccessDeniedError("local_only", "This endpoint is only available from localhost.")
    origin = request.headers.get("origin")
    if origin is not None and origin not in request.app.state.settings.cors_origins:
        raise AccessDeniedError("origin_not_allowed", "Requests from this origin are not allowed.")


def require_local_access(request: Request) -> None:
    """The existing local endpoints: reads for anyone on this machine; writes
    from a browser need the owner's session and CSRF token, and writes from
    a command-line client need the local operator token."""
    require_local_origin(request)
    if request.method in _READ_METHODS:
        return
    if not is_browser(request):
        if (request.method, request.url.path) in TOKEN_EXEMPT:
            return
        expected = getattr(request.app.state, "local_token", None)
        if not local_token.matches(expected, request.headers.get(local_token.HEADER)):
            raise AccessDeniedError("local_token_required",
                                    f"Send the local operator token in the {local_token.HEADER} header.")
        return
    if current_session(request) is None:
        raise AccessDeniedError("browser_write_not_allowed", "Sign in to change anything from a browser.")
    _check_csrf(request)


def owner(scope: str) -> Callable[[Request], SessionInfo]:
    """Dependency: the signed-in owner, holding ``scope``; CSRF-checked for writes."""
    return _owner(scope, csrf=True)


def owner_without_csrf(scope: str) -> Callable[[Request], SessionInfo]:
    """Like ``owner`` but without the CSRF check, for the two writes that must
    work in a tab that holds no token: unlock (it needs the password instead)
    and logout (it only gives up access)."""
    return _owner(scope, csrf=False)


def _owner(scope: str, *, csrf: bool) -> Callable[[Request], SessionInfo]:
    def dependency(request: Request) -> SessionInfo:
        require_local_origin(request)
        info = current_session(request)
        if info is None:
            raise AuthenticationRequiredError()
        if csrf and request.method not in _READ_METHODS:
            _check_csrf(request)
        if scope not in info.scopes:
            raise AccessDeniedError("insufficient_scope", "This session may not do that.")
        return info
    return dependency


def device(scope: str) -> Callable[[Request], DevicePrincipal]:
    """Dependency: the device whose credential is presented, holding ``scope``."""
    def dependency(request: Request) -> DevicePrincipal:
        require_device_client(request)
        scheme, _, credential = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer":
            raise DeviceAuthenticationError(headers={"WWW-Authenticate": "Bearer"})
        service: DeviceService = request.app.state.device_service
        principal = service.authenticate(credential.strip())
        if scope not in principal.scopes:
            raise AccessDeniedError("insufficient_scope", "This credential may not do that.")
        return principal
    return dependency


def require_device_client(request: Request) -> None:
    """Local and not a browser (the pairing claim, before a device has a credential)."""
    require_local_origin(request)
    if is_browser(request):
        raise AccessDeniedError("browser_not_allowed", "Device endpoints are not for browsers.")


def current_session(request: Request) -> Optional[SessionInfo]:
    """The owner session named by the cookie, looked up once per request."""
    cached: Optional[SessionInfo]
    try:
        cached = request.state.owner_session
    except AttributeError:
        token = request.cookies.get(SESSION_COOKIE)
        auth: AuthService = request.app.state.auth_service
        cached = auth.authenticate(token) if token else None
        request.state.owner_session = cached
    return cached


def _check_csrf(request: Request) -> None:
    token = request.cookies.get(SESSION_COOKIE) or ""
    if not csrf_matches(token, request.headers.get(CSRF_HEADER)):
        raise AccessDeniedError("csrf_failed", "The request is missing a valid CSRF token; reload and retry.")
