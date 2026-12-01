"""The real agent and API over TLS, on a free loopback port only.

Certificates are TEST FIXTURES made for each test in pytest's temporary
folder by a throwaway CA; nothing is installed or added to any trust store.
Database rows go to the TEST database. The owner and every credential are
SYNTHETIC.
"""

from __future__ import annotations

import datetime as dt
import http.client
import logging
import os
import socket
import subprocess
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from fastapi.testclient import TestClient

from aether_agent.collector import LiveReading, os_family
from aether_agent.config import AgentConfig, ConfigError
from aether_agent.identity import Identity
from aether_agent.lifecycle import Agent, AgentError
from aether_agent.tls import TlsConfigError, ca_fingerprint, client_context
from aether_agent.transport import CertificateRefused, Response, Transport, TransportError
from aether_api.actions import ActionService
from aether_api.auth import AuthService
from aether_api.config import Settings
from aether_api.database import Database
from aether_api.devices import DeviceService
from aether_api.forwarding import FORWARDING_HEADERS
from aether_api.main import create_app
from aether_api.system_info import SystemInfoProvider

from ..tls_fixtures import NOW, FixtureCA, self_signed
from .conftest import CountingFetch

OWNER, PASSWORD = "fixture_owner", "TEST_FIXTURE tls horse 12"
PLATFORM = os_family()
pytestmark = pytest.mark.skipif(PLATFORM is None, reason="the agent supports macOS, Windows and Linux only")


# ---------- servers ----------


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextmanager
def serve(app: Any, issued: Issued | None, port: int | None = None) -> Iterator[int]:
    """The app under uvicorn on 127.0.0.1, with TLS when ``issued`` is given.
    Uvicorn's defaults are kept (including proxy_headers), as in the README."""
    port = port or _free_port()
    tls = {"ssl_certfile": str(issued.cert), "ssl_keyfile": str(issued.key)} if issued else {}
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", **tls))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline and thread.is_alive(), "server did not start"
        time.sleep(0.01)
    try:
        yield port
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        assert not thread.is_alive(), "server did not shut down"


@dataclass
class Stack:
    app: Any
    owner: TestClient
    csrf: str
    ca: FixtureCA

    def pairing(self) -> dict[str, Any]:
        response = self.owner.post("/api/v1/devices/pairings", headers={"X-CSRF-Token": self.csrf},
                                   json={"name": "TEST_FIXTURE tls device", "platform": PLATFORM})
        assert response.status_code == 201, response.text
        return response.json()  # type: ignore[no-any-return]

    def approve(self, pairing_id: str, code: str) -> None:
        response = self.owner.post(f"/api/v1/devices/pairings/{pairing_id}/approve",
                                   headers={"X-CSRF-Token": self.csrf}, json={"confirmation_code": code})
        assert response.status_code == 200, response.text

    def device(self, device_id: str) -> dict[str, Any]:
        return self.owner.get(f"/api/v1/devices/{device_id}").json()  # type: ignore[no-any-return]


@pytest.fixture
def stack(clean_test_db: Database, tmp_path: Path) -> Stack:
    settings = Settings()
    auth = AuthService(clean_test_db, settings)
    auth.create_owner(OWNER, PASSWORD)
    app = create_app(settings, SystemInfoProvider(CountingFetch()), database=clean_test_db, auth_service=auth,
                     device_service=DeviceService(clean_test_db), action_service=ActionService(clean_test_db))
    owner = TestClient(app, client=("127.0.0.1", 50000))      # the owner uses the local, in-process API
    login = owner.post("/api/v1/auth/login", json={"username": OWNER, "password": PASSWORD})
    assert login.status_code == 200, login.text
    return Stack(app, owner, login.json()["csrf_token"], FixtureCA(tmp_path / "pki"))


def _agent(port: int, state: Path, ca_file: Path | None, scheme: str = "https") -> Agent:
    return Agent(AgentConfig(server_url=f"{scheme}://127.0.0.1:{port}", state_dir=state, interval_s=15,
                             timeout_s=3, max_backoff_s=4, tls_ca_file=ca_file))


def _pair(stack: Stack, agent: Agent) -> str:
    pairing = stack.pairing()
    claimed = agent.claim(pairing["pairing_code"])
    stack.approve(pairing["pairing"]["id"], claimed.confirmation_code)
    assert agent.wait_for_approval(threading.Event(), timeout_s=10, poll_s=0.2) == "approved"
    return claimed.device_id


class StopAfterWaits(threading.Event):
    """Ends a loop after ``n`` waits without sleeping, recording each delay."""

    def __init__(self, n: int) -> None:
        super().__init__()
        self.n, self.waits = n, []

    def wait(self, timeout: float | None = None) -> bool:
        self.waits.append(timeout)
        if len(self.waits) >= self.n:
            self.set()
        return self.is_set()


# ---------- the working path ----------


def test_agent_pairs_and_reports_over_tls(stack: Stack, tmp_path: Path) -> None:
    with serve(stack.app, stack.ca.server()) as port:
        agent = _agent(port, tmp_path / "agent", stack.ca.file)
        device_id = _pair(stack, agent)
        assert agent.store.load().server_ca_sha256 == ca_fingerprint(stack.ca.file)
        assert agent.run(StopAfterWaits(1)) == "stopped"
    device = stack.device(device_id)
    assert device["last_reported"] is not None and device["connectivity"]["reason"] == "agent_stopped"


# ---------- refused certificates: nothing is sent ----------


@pytest.mark.parametrize("make_cert, reason", [
    (lambda ca, tmp: ca.server(valid_until=dt.timedelta(seconds=-1)), "expired"),
    (lambda ca, tmp: ca.server(valid_from=dt.timedelta(days=1)), "not yet valid"),
    (lambda ca, tmp: ca.server(hosts=("other.test",)), "mismatch"),
    (lambda ca, tmp: FixtureCA(tmp / "rogue", "rogue CA").server(), "unable to get local issuer"),
    (lambda ca, tmp: self_signed(tmp), "self"),
])
def test_untrusted_server_certificates_are_refused_before_any_request(
        stack: Stack, tmp_path: Path, make_cert: Any, reason: str) -> None:
    pairing = stack.pairing()
    with serve(stack.app, make_cert(stack.ca, tmp_path)) as port:
        agent = _agent(port, tmp_path / "agent", stack.ca.file)
        with pytest.raises(AgentError, match=reason):
            agent.claim(pairing["pairing_code"])
    assert not agent.store.exists()
    pairings = stack.owner.get("/api/v1/devices/pairings").json()["items"]
    assert [p["state"] for p in pairings] == ["awaiting_device"]          # the code was never used


def test_plain_http_and_tls_never_talk_to_each_other(stack: Stack, tmp_path: Path) -> None:
    with serve(stack.app, stack.ca.server()) as port:
        with pytest.raises(TransportError):
            Transport(f"http://127.0.0.1:{port}", 3).post("/devices/self/heartbeat", {})
    with serve(stack.app, None) as port:
        with pytest.raises(TransportError):
            Transport(f"https://127.0.0.1:{port}", 3, client_context(stack.ca.file)).post("/devices/self/heartbeat", {})


def test_a_credential_is_not_sent_once_the_ca_changes(stack: Stack, tmp_path: Path) -> None:
    other_ca = FixtureCA(tmp_path / "other", "other CA")
    with serve(stack.app, stack.ca.server()) as port:
        device_id = _pair(stack, _agent(port, tmp_path / "agent", stack.ca.file))
    before = stack.device(device_id)["last_reported"]
    with serve(stack.app, other_ca.server(), port):          # same address, certificate from another CA
        swapped = _agent(port, tmp_path / "agent", other_ca.file)
        with pytest.raises(AgentError, match="not the one this computer was paired with"):
            swapped.run(StopAfterWaits(1))
    assert stack.device(device_id)["last_reported"] == before           # nothing reached the server


# ---------- the server refuses bad device traffic over TLS too ----------


def test_revoked_credentials_stop_the_agent(stack: Stack, tmp_path: Path) -> None:
    with serve(stack.app, stack.ca.server()) as port:
        agent = _agent(port, tmp_path / "agent", stack.ca.file)
        device_id = _pair(stack, agent)
        revoked = stack.owner.post(f"/api/v1/devices/{device_id}/revoke", headers={"X-CSRF-Token": stack.csrf})
        assert revoked.status_code == 200, revoked.text
        assert agent.run(StopAfterWaits(3)) == "revoked"


def test_unknown_credentials_replays_and_oversized_bodies_are_refused(stack: Stack, tmp_path: Path) -> None:
    with serve(stack.app, stack.ca.server()) as port:
        agent = _agent(port, tmp_path / "agent", stack.ca.file)
        _pair(stack, agent)
        transport, credential = agent.transport, agent.store.load().credential
        unknown = transport.post("/devices/self/heartbeat", {}, "aetherdev_" + "X" * 43)
        assert unknown.status == 401
        old = {"seq": 1, "sent_at_utc": dt.datetime.now(dt.timezone.utc).isoformat()}
        assert transport.post("/devices/self/goodbye", old, credential).error_code == "message_replayed"
        huge = transport.post("/devices/self/heartbeat", {"padding": "x" * (70 * 1024)}, credential)
        assert huge.status == 413


def test_concurrent_tls_clients_are_served_and_the_server_shuts_down_cleanly(stack: Stack, tmp_path: Path) -> None:
    statuses: list[int] = []
    with serve(stack.app, stack.ca.server()) as port:
        transport = Transport(f"https://127.0.0.1:{port}", 5, client_context(stack.ca.file))

        def call() -> None:
            statuses.append(transport.post("/devices/self/heartbeat", {}, "aetherdev_" + "C" * 43).status)

        threads = [threading.Thread(target=call) for _ in range(12)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
    assert statuses == [401] * 12                      # `serve` also asserts the server thread exited


# ---------- outages, timeouts and backoff ----------


def test_an_unreachable_server_backs_off_within_its_bounds(stack: Stack, tmp_path: Path) -> None:
    with serve(stack.app, stack.ca.server()) as port:
        agent = _agent(port, tmp_path / "agent", stack.ca.file)
        _pair(stack, agent)
    stop = StopAfterWaits(5)                            # the server is gone now
    assert agent.run(stop) == "stopped"
    delays = [d for d in stop.waits if d is not None]
    assert len(delays) == 5 and all(0 < d <= 4 * 1.2 for d in delays)    # capped at max_backoff (+20 % jitter)
    assert delays[1] > delays[0] * 0.8


def test_a_server_that_never_completes_the_handshake_times_out(stack: Stack) -> None:
    with socket.socket() as silent:
        silent.bind(("127.0.0.1", 0))
        silent.listen()
        transport = Transport(f"https://127.0.0.1:{silent.getsockname()[1]}", 1, client_context(stack.ca.file))
        started = time.monotonic()
        with pytest.raises(TransportError):
            transport.post("/devices/self/heartbeat", {})
        assert time.monotonic() - started < 3


# ---------- configuration fails closed ----------


def test_https_requires_a_ca_and_http_rejects_one(stack: Stack, tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="needs --tls-ca-file"):
        AgentConfig(server_url="https://127.0.0.1:8443", state_dir=tmp_path)
    with pytest.raises(ConfigError, match="only used with an https"):
        AgentConfig(server_url="http://127.0.0.1:8000", state_dir=tmp_path, tls_ca_file=stack.ca.file)
    with pytest.raises(ConfigError, match="on this computer"):
        AgentConfig(server_url="https://192.168.2.19:8443", state_dir=tmp_path, tls_ca_file=stack.ca.file)
    with pytest.raises(ValueError, match="needs a TLS context"):
        Transport("https://127.0.0.1:8443", 3)


@pytest.mark.parametrize("content", [b"", b"not a certificate", b"\xff\xfe", "two"])
def test_unusable_ca_files_are_refused(stack: Stack, tmp_path: Path, content: Any) -> None:
    ca_file = tmp_path / "ca.crt"
    ca_file.write_bytes(stack.ca.file.read_bytes() * 2 if content == "two" else content)
    with pytest.raises(TlsConfigError):
        client_context(ca_file)
    with pytest.raises(TlsConfigError):
        ca_fingerprint(ca_file)


# ---------- nothing sensitive in logs; nothing executed ----------


def test_tls_failures_do_not_log_the_credential(stack: Stack, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    credential = "aetherdev_" + "L" * 43
    with serve(stack.app, stack.ca.server("expired", valid_until=dt.timedelta(seconds=-1))) as port:
        transport = Transport(f"https://127.0.0.1:{port}", 3, client_context(stack.ca.file))
        with pytest.raises(CertificateRefused) as refused:
            transport.post("/devices/self/heartbeat", {}, credential)
        agent = _agent(port, tmp_path / "agent", stack.ca.file)
        agent.store.save(Identity(uuid.uuid4(), f"https://127.0.0.1:{port}", "paired", NOW, credential,
                                  ca_fingerprint(stack.ca.file)))
        assert agent.run(StopAfterWaits(2)) == "stopped"      # it keeps retrying, never sending
    assert "expired" in str(refused.value) and credential not in str(refused.value)
    assert any("certificate" in record.getMessage() for record in caplog.records)
    assert all(credential not in record.getMessage() for record in caplog.records)


def test_server_replies_cannot_make_the_agent_run_anything(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the agent must not start processes because of a server reply")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(os, "system", forbidden)

    class Hostile:
        def post(self, path: str, body: dict[str, Any], credential: Any = None, timeout_s: Any = None) -> Any:
            return Response(200, {"status": "online", "command": "rm -rf /", "run": ["calc.exe"]}, None)

    agent = Agent(AgentConfig(state_dir=tmp_path / "agent"), transport=Hostile(),  # type: ignore[arg-type]
                  hardware=lambda: {"os_family": "macos", "os_version": "TEST_FIXTURE", "architecture": "x"},
                  live=lambda: LiveReading(1.0, 2.0, 3.0))
    agent.store.save(Identity(uuid.uuid4(), "http://127.0.0.1:8000", "paired",
                              dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc), "aetherdev_" + "H" * 43))
    assert agent.run(StopAfterWaits(2)) == "stopped"


# ---------- forwarding headers ----------


@pytest.mark.parametrize("header", sorted(name.decode() for name in FORWARDING_HEADERS))
def test_forwarding_headers_are_refused(stack: Stack, header: str) -> None:
    response = stack.owner.get("/api/v1/health", headers={header: "127.0.0.1"})
    assert response.status_code == 400 and response.json()["error"]["code"] == "proxy_headers_not_accepted"


def test_a_spoofed_loopback_address_is_refused_by_the_real_server(stack: Stack) -> None:
    """Uvicorn would rewrite the client address from X-Forwarded-For; the app refuses first."""
    with serve(stack.app, None) as port:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        connection.request("GET", "/api/v1/devices", headers={"X-Forwarded-For": "127.0.0.1"})
        response = connection.getresponse()
        assert response.status == 400
        connection.close()
