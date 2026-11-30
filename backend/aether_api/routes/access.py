"""Access rules for local-development-only endpoints.

There is no authentication yet, so these endpoints refuse every caller that
is not on this machine, and also refuse browser requests from origins outside
the configured CORS list (a page on another site could otherwise make a
user's browser call localhost).

Requests that change state (anything but GET/HEAD) are refused from browsers
altogether, even from an allowed origin. CORS alone does not stop them: a
POST without a body or custom headers is a "simple request" that browsers
send without a preflight, so any page on an allowed origin (e.g. another
project served on localhost:3000) could otherwise trigger an emergency stop
or resume. Browsers always attach Origin (and Sec-Fetch-Site) to such
requests; command-line clients such as curl send neither.
"""

from __future__ import annotations

import ipaddress

from fastapi import Request

_READ_METHODS = frozenset({"GET", "HEAD"})

from ..errors import AccessDeniedError


def _is_loopback(host: str | None) -> bool:
    if not host:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:  # e.g. a non-IP test client name
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped  # ::ffff:127.0.0.1
    return address.is_loopback


def require_local_access(request: Request) -> None:
    if not _is_loopback(request.client.host if request.client else None):
        raise AccessDeniedError("local_only", "This endpoint is only available from localhost.")
    origin = request.headers.get("origin")
    if origin is not None and origin not in request.app.state.settings.cors_origins:
        raise AccessDeniedError("origin_not_allowed", "Requests from this origin are not allowed.")
    if request.method not in _READ_METHODS and (
            origin is not None or "sec-fetch-site" in request.headers):
        raise AccessDeniedError("browser_write_not_allowed",
                                "Browsers may only read from this API until authentication exists.")
