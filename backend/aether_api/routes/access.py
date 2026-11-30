"""Access rules for local-development-only endpoints.

There is no authentication yet, so these endpoints refuse every caller that
is not on this machine, and also refuse browser requests from origins outside
the configured CORS list (a page on another site could otherwise make a
user's browser call localhost).
"""

from __future__ import annotations

import ipaddress

from fastapi import Request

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
