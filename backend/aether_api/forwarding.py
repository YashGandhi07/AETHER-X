"""Refuses requests that carry proxy forwarding headers.

NORTHFLINT is served directly, never behind a proxy, and its local-only checks
trust the address of the connecting socket. Uvicorn by default rewrites that
address from X-Forwarded-For when the connection comes from 127.0.0.1, so
behind any local reverse proxy a remote client could claim to be loopback.
Refusing these headers outright closes that path whatever flags the server
was started with; supporting a proxy later means replacing this with an
explicit list of trusted proxies.
"""

from __future__ import annotations

import json
from typing import Any, Awaitable, Callable

FORWARDING_HEADERS = frozenset({
    b"forwarded", b"x-forwarded-for", b"x-forwarded-host", b"x-forwarded-proto",
    b"x-forwarded-port", b"x-forwarded-prefix", b"x-real-ip",
})

Scope = dict[str, Any]
Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]


class RefuseForwardingHeaders:
    def __init__(self, app: Callable[[Scope, Receive, Send], Awaitable[None]]) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and any(name.lower() in FORWARDING_HEADERS for name, _ in scope["headers"]):
            body = json.dumps({"error": {"code": "proxy_headers_not_accepted",
                                         "message": "This server is not used behind a proxy; "
                                                    "forwarding headers are refused."}}).encode()
            await send({"type": "http.response.start", "status": 400,
                        "headers": [(b"content-type", b"application/json"),
                                    (b"content-length", str(len(body)).encode())]})
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)
