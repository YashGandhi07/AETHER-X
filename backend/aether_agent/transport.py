"""Bounded HTTP to the NORTHFLINT server, standard library only.

* Every request has a timeout; responses larger than MAX_RESPONSE_BYTES are
  refused, so a misbehaving server cannot make the agent use much memory.
* Redirects are never followed and environment proxies are ignored: the
  credential is only ever sent to the configured server.
* HTTPS uses only the context from ``tls.client_context`` (one pinned CA,
  host name checked); there is no fallback to the system trust store. A
  refused certificate fails the handshake, before any request is sent.
* The credential goes in the Authorization header and nowhere else; errors
  and logs never include headers or bodies.
"""

from __future__ import annotations

import http.client
import json
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Optional

from . import __version__

MAX_RESPONSE_BYTES = 64 * 1024


class TransportError(Exception):
    """The server could not be reached or answered with something unusable (retryable)."""


@dataclass(frozen=True)
class Response:
    status: int
    body: dict[str, Any]
    retry_after_s: Optional[float]

    @property
    def error_code(self) -> Optional[str]:
        error = self.body.get("error")
        return error.get("code") if isinstance(error, dict) else None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class CertificateRefused(TransportError):
    """The server's TLS certificate failed verification; nothing was sent."""


class Transport:
    def __init__(self, base_url: str, timeout_s: float, tls_context: Optional[ssl.SSLContext] = None) -> None:
        if base_url.startswith("https://") and tls_context is None:
            raise ValueError("an https server needs a TLS context")       # never the system defaults
        self.base_url = base_url
        self.timeout_s = timeout_s
        handlers: list[urllib.request.BaseHandler] = [urllib.request.ProxyHandler({}), _NoRedirect()]
        if tls_context is not None:
            handlers.append(urllib.request.HTTPSHandler(context=tls_context))
        self._opener = urllib.request.build_opener(*handlers)

    def post(self, path: str, body: dict[str, Any], credential: Optional[str] = None,
             timeout_s: Optional[float] = None) -> Response:
        data = json.dumps(body, separators=(",", ":")).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": f"aether-x-agent/{__version__}"}
        if credential is not None:
            headers["Authorization"] = f"Bearer {credential}"
        request = urllib.request.Request(f"{self.base_url}/api/v1{path}", data=data, headers=headers, method="POST")
        try:
            with self._opener.open(request, timeout=timeout_s or self.timeout_s) as reply:
                return self._read(reply.status, reply)
        except urllib.error.HTTPError as reply:
            with reply:
                return self._read(reply.code, reply)
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, ssl.SSLCertVerificationError):
                raise CertificateRefused(f"the server's certificate was refused: {reason.verify_message}") from None
            raise TransportError(f"cannot reach the server: {type(reason).__name__}") from None

    def _read(self, status: int, reply: Any) -> Response:
        try:
            raw = reply.read(MAX_RESPONSE_BYTES + 1)
        except (OSError, http.client.HTTPException):
            if status < 300:
                raise TransportError("the server's response was cut off") from None
            raw = b""                                  # an error status is enough; its body is optional
        if len(raw) > MAX_RESPONSE_BYTES:
            raise TransportError("the server's response was too large")
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            body = {}
        retry_after = reply.headers.get("Retry-After") if reply.headers else None
        try:
            retry = float(retry_after) if retry_after is not None else None
        except ValueError:
            retry = None
        return Response(status=status, body=body if isinstance(body, dict) else {}, retry_after_s=retry)
