"""Which requests may come from beyond this machine.

Every endpoint is loopback-only, enforced here once for the whole app, so
an endpoint without its own check (or a server accidentally bound to
0.0.0.0) still serves nothing to another computer.

``REMOTE_AGENT_ENDPOINTS`` is the complete list a future LAN step may open,
and only to device agents over HTTPS: pairing a device and its heartbeats.
Owner endpoints, the dashboard, telemetry, benchmarks, actions and the docs
stay local. ``REMOTE_AGENTS_AVAILABLE`` is off in this version; turning it on
is the LAN step itself (see SECURITY.md, Section 7C), together with the
route-level checks that still require loopback.
"""

from __future__ import annotations

import ipaddress
import json
from typing import Any, Awaitable, Callable

REMOTE_AGENTS_AVAILABLE = False

REMOTE_AGENT_ENDPOINTS = frozenset({
    ("POST", "/api/v1/devices/pair/claim"),
    ("POST", "/api/v1/devices/self/heartbeat"),
    ("POST", "/api/v1/devices/self/goodbye"),
})

Scope = dict[str, Any]
Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]


def is_loopback(host: str | None) -> bool:
    if not host:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:                                  # e.g. a non-IP test client name
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped                   # ::ffff:127.0.0.1
    return address.is_loopback


def rate_limit_key(host: str | None) -> str:
    """Who a guess counts against. An IPv6 host normally holds a whole /64
    and can switch addresses within it freely, so the /64 is one client;
    an IPv4 address (or IPv4-mapped IPv6) is one client. Always the socket
    address: forwarding headers are refused, never trusted."""
    try:
        address = ipaddress.ip_address(host or "")
    except ValueError:
        return host or "unknown"
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        return str(ipaddress.IPv6Network((address, 64), strict=False))
    return str(address)


def remote_request_allowed(method: str, path: str, scheme: str, remote_agents: bool) -> bool:
    return remote_agents and scheme == "https" and (method, path) in REMOTE_AGENT_ENDPOINTS


class NetworkPolicy:
    def __init__(self, app: Callable[[Scope, Receive, Send], Awaitable[None]],
                 remote_agents: bool = REMOTE_AGENTS_AVAILABLE) -> None:
        self.app = app
        self.remote_agents = remote_agents

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            client = scope.get("client")
            if not is_loopback(client[0] if client else None) and not remote_request_allowed(
                    scope.get("method", "GET"), scope["path"], scope.get("scheme", "http"), self.remote_agents):
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                    return
                body = json.dumps({"error": {"code": "local_only",
                                             "message": "This server only answers requests from this computer."}}).encode()
                await send({"type": "http.response.start", "status": 403,
                            "headers": [(b"content-type", b"application/json"),
                                        (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)
