"""The real agent against the real API (uvicorn on a free loopback port).

Commits to the PostgreSQL TEST database (rows deleted before each test). The
owner and password are SYNTHETIC TEST FIXTURES; the agent reads THIS
machine's real hardware and load (light: one 0.5 s CPU window per heartbeat).
Agent state lives in pytest's temporary folders, outside the repository.
"""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx2
import pytest
import uvicorn

from aether_agent.collector import hardware_report, os_family
from aether_agent.config import AgentConfig
from aether_agent.identity import IdentityStore
from aether_agent.lifecycle import Agent, AlreadyRunningError, InstanceLock
from aether_agent.transport import Response, Transport
from aether_api.actions import ActionService
from aether_api.auth import AuthService
from aether_api.config import Settings
from aether_api.database import Database
from aether_api.devices import DeviceService
from aether_api.main import create_app
from aether_api.system_info import SystemInfoProvider

from .conftest import CountingFetch

OWNER, PASSWORD = "fixture_owner", "TEST_FIXTURE agent horse 12"
PLATFORM = os_family()
pytestmark = pytest.mark.skipif(PLATFORM is None, reason="the agent supports macOS, Windows and Linux only")
BACKEND_DIR = Path(__file__).resolve().parents[2]


@dataclass
class ShiftableClock:
    """Real time plus an offset the test can move forward (e.g. past the heartbeat rate limit)."""

    offset: timedelta = field(default_factory=timedelta)

    def __call__(self) -> datetime:
        return datetime.now(timezone.utc) + self.offset


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextmanager
def serve(app: Any, port: int) -> Iterator[str]:
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "server did not start"
        time.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@dataclass
class Stack:
    db: Database
    clock: ShiftableClock
    app: Any
    port: int

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"


@pytest.fixture
def stack(clean_test_db: Database) -> Stack:
    clock = ShiftableClock()
    settings = Settings()
    auth = AuthService(clean_test_db, settings, clock=clock)
    auth.create_owner(OWNER, PASSWORD)
    app = create_app(settings, SystemInfoProvider(CountingFetch()), database=clean_test_db, auth_service=auth,
                     device_service=DeviceService(clean_test_db, clock=clock),
                     action_service=ActionService(clean_test_db, clock=clock))
    return Stack(clean_test_db, clock, app, _free_port())


class Owner:
    """The owner, as a command-line client of the real server (no browser)."""

    def __init__(self, base: str) -> None:
        self.http = httpx2.Client(base_url=f"{base}/api/v1", timeout=10)
        response = self.http.post("/auth/login", json={"username": OWNER, "password": PASSWORD})
        assert response.status_code == 200, response.text
        self.headers = {"X-CSRF-Token": response.json()["csrf_token"]}

    def create_pairing(self, name: str = "TEST_FIXTURE this Mac") -> dict[str, Any]:
        response = self.http.post("/devices/pairings", headers=self.headers,
                                  json={"name": name, "platform": PLATFORM})
        assert response.status_code == 201, response.text
        return response.json()  # type: ignore[no-any-return]

    def approve(self, pairing_id: str, code: str) -> None:
        response = self.http.post(f"/devices/pairings/{pairing_id}/approve", headers=self.headers,
                                  json={"confirmation_code": code})
        assert response.status_code == 200, response.text

    def device(self, device_id: str) -> dict[str, Any]:
        return self.http.get(f"/devices/{device_id}").json()  # type: ignore[no-any-return]


def _agent(stack: Stack, tmp_path: Path) -> Agent:
    return Agent(AgentConfig(server_url=stack.base, state_dir=tmp_path / "agent", interval_s=15, timeout_s=5))


def _pair(stack: Stack, tmp_path: Path, owner: Owner) -> tuple[Agent, str]:
    agent = _agent(stack, tmp_path)
    created = owner.create_pairing()
    claimed = agent.claim(created["pairing_code"])
    result: dict[str, str] = {}
    waiter = threading.Thread(target=lambda: result.update(r=agent.wait_for_approval(threading.Event(), 30, 0.2)))
    waiter.start()
    time.sleep(0.3)
    assert agent.store.load().state == "pending"        # not usable before approval
    owner.approve(created["pairing"]["id"], claimed.confirmation_code)
    waiter.join(timeout=30)
    assert result["r"] == "approved" and agent.store.load().state == "paired"
    stack.clock.offset += timedelta(seconds=11)          # the approval poll counted as a heartbeat
    return agent, claimed.device_id


_RUNNING: list[tuple[threading.Event, threading.Thread]] = []


@pytest.fixture(autouse=True)
def _stop_every_agent() -> Iterator[None]:
    """Even when a test fails midway, no agent loop outlives it."""
    yield
    while _RUNNING:
        stop, thread = _RUNNING.pop()
        stop.set()
        thread.join(timeout=15)
        assert not thread.is_alive(), "an agent loop did not stop"


def _start(agent: Agent, stop: threading.Event, target: Any, name: str = "agent-under-test") -> threading.Thread:
    thread = threading.Thread(target=target, name=name, daemon=True)
    _RUNNING.append((stop, thread))
    thread.start()
    return thread


def run_bounded(agent: Agent, seconds: float = 20) -> str:
    """agent.run with a deadline: a regression fails the test instead of hanging it."""
    stop, outcome = threading.Event(), {}
    thread = _start(agent, stop, lambda: outcome.update(o=agent.run(stop)))
    thread.join(timeout=seconds)
    if thread.is_alive():
        stop.set()
        thread.join(timeout=10)
        return "still running at the deadline"
    return outcome["o"]


def _run_until_first_beat(agent: Agent) -> tuple[threading.Thread, threading.Event, list[Response], dict[str, str]]:
    stop, beat = threading.Event(), threading.Event()
    seen: list[Response] = []
    outcome: dict[str, str] = {}

    def on_beat(reply: Response) -> None:
        seen.append(reply)
        if reply.status == 200:
            beat.set()

    thread = _start(agent, stop, lambda: outcome.update(o=agent.run(stop, on_beat)))
    assert beat.wait(20), f"no accepted heartbeat: {[(r.status, r.error_code) for r in seen]}"
    return thread, stop, seen, outcome


def test_agent_pairs_reports_real_hardware_and_stops_cleanly(stack: Stack, tmp_path: Path) -> None:
    with serve(stack.app, stack.port):
        owner = Owner(stack.base)
        agent, device_id = _pair(stack, tmp_path, owner)
        thread, stop, _, outcome = _run_until_first_beat(agent)
        device = owner.device(device_id)
        assert device["status"] == "online" and device["registration"] == "paired"
        reported = device["last_reported"]
        real = hardware_report()
        assert {k: v for k, v in reported["hardware"].items() if v is not None} == real
        assert "heartbeat" in reported["capabilities"] and reported["interval_s"] == 15
        assert 0 <= reported["cpu_utilization_percent"] <= 100
        # Only genuine devices: exactly the one that paired.
        assert [d["id"] for d in owner.http.get("/devices").json()["items"]] == [device_id]

        started = time.monotonic()
        stop.set()
        thread.join(timeout=10)
        assert not thread.is_alive() and time.monotonic() - started < 5 and outcome["o"] == "stopped"
        stopped = owner.device(device_id)
        assert (stopped["status"], stopped["connectivity"]["reason"]) == ("offline", "agent_stopped")
    with InstanceLock(tmp_path / "agent"):            # the lock was released
        pass
    assert not [t for t in threading.enumerate() if t.name == "agent-under-test"]


def test_replayed_heartbeat_is_refused_by_the_real_server(stack: Stack, tmp_path: Path) -> None:
    with serve(stack.app, stack.port):
        owner = Owner(stack.base)
        agent, device_id = _pair(stack, tmp_path, owner)
        sent: list[dict[str, Any]] = []
        original = agent.transport.post

        def recording_post(path: str, body: dict[str, Any], *args: Any, **kwargs: Any) -> Response:
            sent.append(body)
            return original(path, body, *args, **kwargs)

        agent.transport.post = recording_post  # type: ignore[method-assign]
        thread, stop, _, _ = _run_until_first_beat(agent)
        stop.set()
        thread.join(timeout=10)
        stack.clock.offset += timedelta(seconds=11)
        replay = Transport(stack.base, 5).post("/devices/self/heartbeat", sent[0], agent.store.load().credential)
        assert replay.status == 409 and replay.error_code == "message_replayed"
        forged = Transport(stack.base, 5).post("/devices/self/heartbeat", {**sent[0], "seq": sent[0]["seq"] + 10**6},
                                               "aetherdev_" + "x" * 43)
        assert forged.status == 401


def test_agent_waits_for_a_backend_that_is_not_up_yet(stack: Stack, tmp_path: Path) -> None:
    with serve(stack.app, stack.port):
        owner = Owner(stack.base)
        agent, device_id = _pair(stack, tmp_path, owner)
    # The server is down now: the agent backs off (2 s, then 4 s) instead of failing.
    stop, beat = threading.Event(), threading.Event()
    statuses: list[int] = []
    thread = _start(agent, stop, lambda: agent.run(stop, lambda r: (statuses.append(r.status),
                                                                     r.status == 200 and beat.set())))
    time.sleep(1.0)
    assert not beat.is_set()
    with serve(stack.app, stack.port):
        assert beat.wait(15), "the agent did not reconnect"
        assert Owner(stack.base).device(device_id)["status"] == "online"
        stop.set()
        thread.join(timeout=10)
    assert not thread.is_alive()


def test_revoked_agent_stops_and_cannot_talk_again(stack: Stack, tmp_path: Path) -> None:
    with serve(stack.app, stack.port):
        owner = Owner(stack.base)
        agent, device_id = _pair(stack, tmp_path, owner)
        revoked = owner.http.post(f"/devices/{device_id}/revoke", headers=owner.headers)
        assert revoked.status_code == 200
        assert run_bounded(agent) == "revoked"
        assert owner.device(device_id)["status"] == "revoked"


def _raise_if_refused(agent: Agent) -> None:
    """Runs a second agent for at most 5 s; it must raise AlreadyRunningError at once."""
    errors: list[BaseException] = []
    stop = threading.Event()

    def target() -> None:
        try:
            agent.run(stop)
        except BaseException as exc:  # noqa: BLE001 - re-raised below
            errors.append(exc)

    thread = _start(agent, stop, target, name="second-agent")
    thread.join(timeout=5)
    stop.set()
    thread.join(timeout=10)
    if errors:
        raise errors[0]


def test_second_agent_on_the_same_state_is_refused(stack: Stack, tmp_path: Path) -> None:
    with serve(stack.app, stack.port):
        owner = Owner(stack.base)
        agent, _ = _pair(stack, tmp_path, owner)
        thread, stop, _, _ = _run_until_first_beat(agent)
        with pytest.raises(AlreadyRunningError):
            _raise_if_refused(_agent(stack, tmp_path))
        stop.set()
        thread.join(timeout=10)


def test_cli_stops_on_ctrl_c_and_leaves_no_process(stack: Stack, tmp_path: Path) -> None:
    with serve(stack.app, stack.port):
        owner = Owner(stack.base)
        _, device_id = _pair(stack, tmp_path, owner)
        state = tmp_path / "agent"
        command = [sys.executable, "-m", "aether_agent", "--server", stack.base, "--state-dir", str(state),
                   "--interval", "15", "run"]
        env = {**os.environ, "PYTHONPATH": str(BACKEND_DIR), "PYTHONUNBUFFERED": "1"}
        process = subprocess.Popen(command, cwd=BACKEND_DIR, env=env, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True)
        try:
            lines: list[str] = []
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                line = process.stdout.readline()  # type: ignore[union-attr]
                lines.append(line)
                if "heartbeat accepted" in line:
                    break
            assert any("heartbeat accepted" in line for line in lines), "".join(lines)
            second = subprocess.run(command, cwd=BACKEND_DIR, env=env, capture_output=True, text=True, timeout=30)
            assert second.returncode == 2 and "already running" in second.stderr
            process.send_signal(signal.SIGINT)
            remaining, _ = process.communicate(timeout=15)
        finally:
            if process.poll() is None:
                process.kill()
        output = "".join(lines) + remaining
        assert process.returncode == 0 and "Stopped." in output
        credential = IdentityStore(state).load().credential
        assert credential not in output                     # never printed
        assert owner.device(device_id)["connectivity"]["reason"] == "agent_stopped"
    leftovers = subprocess.run(["pgrep", "-f", str(state)], capture_output=True, text=True)
    assert leftovers.stdout.strip() == "", "an agent process is still running"
