"""Shared helpers for the Section 5 tests (accounts, devices, actions).

Everything here is a TEST FIXTURE: the owner, its password and every device
are synthetic and exist only in the PostgreSQL TEST database (rows are
deleted before each test). The "device agent" is a TEST DOUBLE that speaks
the device API over HTTP; it never runs anything on a real machine.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from fastapi import FastAPI
from fastapi.testclient import TestClient

from aether_api.actions import ActionService
from aether_api.auth import AuthService
from aether_api.config import Settings
from aether_api.database import Database
from aether_api.devices import DeviceService
from aether_api.main import create_app
from aether_api.system_info import SystemInfoProvider
from aether_api.telemetry import TelemetryService

from .conftest import CountingFetch

OWNER = "fixture_owner"
PASSWORD = "TEST_FIXTURE correct horse 42"     # synthetic, used only against the test database
LOCAL = ("127.0.0.1", 50000)
DASHBOARD = "http://127.0.0.1:3000"


@dataclass
class FakeClock:
    """Wall clock for sessions, pairings and actions; tests move it by hand."""

    now: datetime = field(default_factory=lambda: datetime(2030, 1, 1, 12, tzinfo=timezone.utc))

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


@dataclass
class Env:
    app: FastAPI
    db: Database
    clock: FakeClock
    auth: AuthService
    devices: DeviceService
    actions: ActionService

    def client(self, host: tuple[str, int] = LOCAL) -> TestClient:
        return TestClient(self.app, raise_server_exceptions=False, client=host)

    def agent(self, host: tuple[str, int] = LOCAL, platform: str = "linux") -> "FakeAgent":
        """A TEST DOUBLE agent on the same fake clock as the server."""
        return FakeAgent(self.client(host), self.clock, platform)


def make_env(db: Database, *, settings: Optional[Settings] = None, create_owner: bool = True,
             telemetry_service: Optional[TelemetryService] = None) -> Env:
    settings = settings or Settings()
    clock = FakeClock()
    # The real, persistent (PostgreSQL) rate limiter, on the fake clock.
    auth = AuthService(db, settings, clock=clock)
    devices = DeviceService(db, clock=clock)
    actions = ActionService(db, clock=clock)
    app = create_app(settings, SystemInfoProvider(CountingFetch()), database=db, auth_service=auth,
                     device_service=devices, action_service=actions, telemetry_service=telemetry_service)
    if create_owner:
        auth.create_owner(OWNER, PASSWORD)
    return Env(app, db, clock, auth, devices, actions)


def login(client: TestClient, password: str = PASSWORD) -> str:
    """Signs in; returns the CSRF token (the session cookie stays in the client)."""
    response = client.post("/api/v1/auth/login", json={"username": OWNER, "password": password},
                           headers={"Origin": DASHBOARD})
    assert response.status_code == 200, response.text
    return response.json()["csrf_token"]  # type: ignore[no-any-return]


def owner_headers(csrf: str) -> dict[str, str]:
    return {"Origin": DASHBOARD, "X-CSRF-Token": csrf}


class FakeAgent:
    """TEST DOUBLE device agent: claims a pairing code, then reports and
    executes allowlisted actions by returning canned, synthetic results."""

    def __init__(self, client: TestClient, clock: Optional[FakeClock] = None, platform: str = "linux") -> None:
        self.client = client
        self.clock = clock or FakeClock()
        self.platform = platform
        self.seq = 0
        self.device_id: Optional[uuid.UUID] = None
        self.credential: Optional[str] = None
        self.confirmation_code: Optional[str] = None

    @property
    def auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.credential}"}

    def claim(self, code: str) -> Any:
        response = self.client.post("/api/v1/devices/pair/claim", json={"pairing_code": code})
        if response.status_code == 201:
            body = response.json()
            self.device_id = uuid.UUID(body["device_id"])
            self.credential = body["credential"]
            self.confirmation_code = body["confirmation_code"]
        return response

    def next_seq(self) -> int:
        self.seq += 1
        return self.seq

    def heartbeat(self, *, seq: Optional[int] = None, **report: Any) -> Any:
        body: dict[str, Any] = {
            "seq": seq if seq is not None else self.next_seq(),
            "sent_at_utc": self.clock.now.isoformat(),
            "agent_version": "0.0.0-test-fixture", "interval_s": 30,
            "hardware": {"os_family": self.platform, "os_version": "TEST_FIXTURE 1.0", "architecture": "fixture64",
                         "cpu_model": "TEST_FIXTURE CPU", "cpu_logical_count": 4, "memory_total_bytes": 8 * 1024 ** 3},
            "capabilities": ["heartbeat", "telemetry.cpu"],
            **report,
        }
        return self.client.post("/api/v1/devices/self/heartbeat", headers=self.auth, json=body)

    def goodbye(self, *, seq: Optional[int] = None) -> Any:
        return self.client.post("/api/v1/devices/self/goodbye", headers=self.auth, json={
            "seq": seq if seq is not None else self.next_seq(), "sent_at_utc": self.clock.now.isoformat()})

    def take(self) -> Any:
        return self.client.post("/api/v1/devices/self/actions/next", headers=self.auth)

    def report(self, action_id: str, outcome: str = "succeeded", **body: Any) -> Any:
        if outcome == "succeeded" and "result" not in body:
            body["result"] = {"agent_version": "0.0.0-test-fixture"}
        return self.client.post(f"/api/v1/devices/self/actions/{action_id}/result", headers=self.auth,
                                json={"outcome": outcome, **body})


def pair_device(env: Env, owner: TestClient, csrf: str, name: str = "TEST_FIXTURE laptop",
                platform: str = "linux") -> FakeAgent:
    """Runs the whole pairing flow; returns the paired test-double agent."""
    created = owner.post("/api/v1/devices/pairings", headers=owner_headers(csrf),
                         json={"name": name, "platform": platform})
    assert created.status_code == 201, created.text
    agent = env.agent(platform=platform)
    assert agent.claim(created.json()["pairing_code"]).status_code == 201
    approved = owner.post(f"/api/v1/devices/pairings/{created.json()['pairing']['id']}/approve",
                          headers=owner_headers(csrf), json={"confirmation_code": agent.confirmation_code})
    assert approved.status_code == 200, approved.text
    return agent
