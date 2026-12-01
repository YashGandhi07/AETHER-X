"""The app-wide network policy (Section 7C): every non-loopback client is
refused before any route runs, the route-level checks still refuse on their
own, and forged forwarding headers cannot reset a rate limit."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from aether_api import network
from aether_api.config import Settings
from aether_api.database import Database
from aether_api.errors import AccessDeniedError
from aether_api.main import create_app
from aether_api.network import REMOTE_AGENT_ENDPOINTS, NetworkPolicy
from aether_api.routes.access import require_device_client, require_local_origin

from .account_support import Env, make_env

REMOTE = ["192.168.2.19", "10.0.0.7", "172.16.0.1", "169.254.1.1", "8.8.8.8", "fe80::1", "2001:db8::1",
          "::ffff:192.168.2.19", "testclient"]
LAN_IP = "192.168.77.20"


# ---------- the network policy ----------


@pytest.mark.parametrize("host", REMOTE)
@pytest.mark.parametrize("path", ["/api/v1/health", "/api/v1/system", "/docs", "/redoc", "/openapi.json",
                                  "/api/v1/devices/self/heartbeat"])
def test_policy_refuses_every_remote_client_including_formerly_open_endpoints(host: str, path: str) -> None:
    client = TestClient(create_app(Settings()), client=(host, 50000), raise_server_exceptions=False)
    response = client.get(path)
    assert response.status_code == 403 and response.json()["error"]["code"] == "local_only"


@pytest.mark.parametrize("host", ["127.0.0.1", "127.8.9.10", "::1", "::ffff:127.0.0.1"])
def test_policy_serves_loopback(host: str) -> None:
    client = TestClient(create_app(Settings()), client=(host, 50000))
    assert client.get("/api/v1/health").status_code == 200


def test_policy_allowlist_is_only_the_agent_endpoints_and_they_exist() -> None:
    routes = {(method.upper(), path) for path, ops in create_app(Settings()).openapi()["paths"].items()
              for method in ops}
    assert REMOTE_AGENT_ENDPOINTS <= routes
    assert {path for _, path in REMOTE_AGENT_ENDPOINTS} == {
        "/api/v1/devices/pair/claim", "/api/v1/devices/self/heartbeat", "/api/v1/devices/self/goodbye"}
    assert network.REMOTE_AGENTS_AVAILABLE is False


def test_policy_once_enabled_would_still_require_https_and_an_allowlisted_endpoint() -> None:
    inner = FastAPI()

    @inner.post("/api/v1/devices/self/heartbeat")
    def heartbeat() -> dict[str, str]:
        return {"reached": "yes"}

    @inner.post("/api/v1/devices/pairings")
    def owner_only() -> dict[str, str]:
        return {"reached": "yes"}

    app = NetworkPolicy(inner, remote_agents=True)
    https = TestClient(app, base_url="https://aether.test", client=(LAN_IP, 50000))
    http = TestClient(app, base_url="http://aether.test", client=(LAN_IP, 50000))
    assert https.post("/api/v1/devices/self/heartbeat").json() == {"reached": "yes"}
    assert http.post("/api/v1/devices/self/heartbeat").status_code == 403
    assert https.post("/api/v1/devices/pairings").status_code == 403
    assert https.get("/api/v1/devices/self/heartbeat").status_code == 403       # wrong method


@pytest.mark.parametrize("host", ["192.168.2.19", "8.8.8.8", "testclient"])
def test_route_checks_refuse_remote_clients_on_their_own(host: str) -> None:
    """The second layer: each route's own check, which must keep refusing
    when the policy later lets agent traffic through."""
    app = create_app(Settings())
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": [], "client": (host, 50000),
                       "app": app, "query_string": b""})
    for check in (require_local_origin, require_device_client):
        with pytest.raises(AccessDeniedError) as refused:
            check(request)
        assert refused.value.code == "local_only"


# ---------- forged addresses and rate limits ----------


def test_forged_forwarding_headers_cannot_escape_a_rate_limit(clean_test_db: Database) -> None:
    env: Env = make_env(clean_test_db)
    client = env.client()
    for _ in range(5):
        client.post("/api/v1/auth/login", json={"username": "fixture_owner", "password": "wrong"})
    locked = client.post("/api/v1/auth/login", json={"username": "fixture_owner", "password": "wrong"})
    assert locked.status_code == 429
    for header in ("X-Forwarded-For", "X-Real-IP", "Forwarded"):
        forged = client.post("/api/v1/auth/login", headers={header: "10.9.8.7"},
                             json={"username": "fixture_owner", "password": "wrong"})
        assert forged.status_code == 400
    assert client.post("/api/v1/auth/login", json={"username": "fixture_owner", "password": "wrong"}
                       ).status_code == 429
