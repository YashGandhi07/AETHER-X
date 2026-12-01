"""Unit tests for the desktop agent (aether_agent): configuration, the
credential on disk, transport limits, the heartbeat loop and shutdown.

The server is a TEST DOUBLE (FakeTransport) or, for the transport tests, a
tiny local HTTP server; hardware readings are SYNTHETIC TEST FIXTURES.
Credentials live in pytest's temporary folders, outside the repository.
"""

from __future__ import annotations

import http.server
import json
import os
import stat
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import pytest

from aether_agent.collector import LiveReading, hardware_report, os_family
from aether_agent.config import AgentConfig, ConfigError, default_state_dir, validate_server_url
from aether_agent.identity import Identity, IdentityError, IdentityStore, describe
from aether_agent.lifecycle import Agent, AgentError, AlreadyRunningError, Backoff, InstanceLock
from aether_agent.transport import MAX_RESPONSE_BYTES, Response, Transport, TransportError

CREDENTIAL = "aetherdev_" + "T" * 43          # synthetic, never valid anywhere
DEVICE = uuid.UUID("00000000-0000-4000-8000-0000000000aa")
HARDWARE = {"os_family": "macos", "os_version": "TEST_FIXTURE 1", "architecture": "fixture64"}
LIVE = LiveReading(cpu_utilization_percent=10.0, memory_utilization_percent=None, uptime_s=5.0)


# ---------- configuration ----------


@pytest.mark.parametrize("url", ["http://127.0.0.1:8000", "http://localhost:8000", "http://[::1]:8000",
                                 "https://127.0.0.1", "http://127.0.0.2:9000/"])
def test_loopback_servers_are_accepted(url: str) -> None:
    assert validate_server_url(url) == url.rstrip("/")


@pytest.mark.parametrize("url", ["http://192.168.2.19:8000", "http://10.0.0.1", "https://example.com",
                                 "http://0.0.0.0:8000", "ftp://127.0.0.1", "http://127.0.0.1:8000/api",
                                 "http://user:pw@127.0.0.1:8000", "http://127.0.0.1:8000?x=1", "127.0.0.1:8000",
                                 "http://localhost.evil.example"])
def test_other_servers_are_refused(url: str) -> None:
    with pytest.raises(ConfigError):
        validate_server_url(url)


@pytest.mark.parametrize("interval", [0, 14, 301, -1])
def test_interval_is_bounded(interval: int, tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        AgentConfig(state_dir=tmp_path, interval_s=interval)


def test_default_state_dirs_are_per_user_and_outside_the_repo() -> None:
    assert default_state_dir({"HOME": "/Users/x"}, "darwin") == Path("/Users/x/Library/Application Support/AETHER X Agent")
    assert default_state_dir({"HOME": "/home/x"}, "linux") == Path("/home/x/.local/state/aether-x-agent")
    assert default_state_dir({"HOME": "C:/u", "LOCALAPPDATA": "C:/u/L"}, "win32") == Path("C:/u/L/AETHER X Agent")


# ---------- the credential on disk ----------


def _identity(state: str = "paired") -> Identity:
    return Identity(device_id=DEVICE, server_url="http://127.0.0.1:8000", state=state,  # type: ignore[arg-type]
                    claimed_at=datetime(2000, 1, 1, tzinfo=timezone.utc), credential=CREDENTIAL)


def test_credential_is_saved_owner_only_and_round_trips(tmp_path: Path) -> None:
    store = IdentityStore(tmp_path / "state")
    store.save(_identity())
    assert stat.S_IMODE(os.stat(tmp_path / "state").st_mode) == 0o700
    assert stat.S_IMODE(os.stat(store.path).st_mode) == 0o600
    assert store.load() == _identity()
    assert CREDENTIAL not in repr(store.load()) and CREDENTIAL not in describe(store.load())
    assert not [p for p in (tmp_path / "state").iterdir() if p.name.startswith(".credential-")]  # no temp left
    assert store.forget() is True and store.forget() is False and not store.exists()


@pytest.mark.parametrize("damage", ["world_readable", "symlink", "garbage", "wrong_prefix", "bad_state"])
def test_unsafe_or_damaged_credentials_are_refused(tmp_path: Path, damage: str) -> None:
    store = IdentityStore(tmp_path / "state")
    store.save(_identity())
    if damage == "world_readable":
        os.chmod(store.path, 0o644)
    elif damage == "symlink":
        target = tmp_path / "elsewhere.json"
        store.path.rename(target)
        store.path.symlink_to(target)
    else:
        data = json.loads(store.path.read_text())
        if damage == "garbage":
            store.path.write_text("{not json")
        elif damage == "wrong_prefix":
            store.path.write_text(json.dumps({**data, "credential": "password123"}))
        else:
            store.path.write_text(json.dumps({**data, "state": "admin"}))
    with pytest.raises(IdentityError) as info:
        store.load()
    assert CREDENTIAL not in str(info.value)


def test_credentials_are_never_stored_inside_a_git_repository(tmp_path: Path) -> None:
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    store = IdentityStore(tmp_path / "repo" / "agent-state")
    with pytest.raises(IdentityError, match="inside a Git repository"):
        store.save(_identity())
    assert not (tmp_path / "repo" / "agent-state").exists()


def test_this_repository_cannot_hold_a_credential() -> None:
    inside = Path(__file__).resolve().parents[2] / "agent-state-test"
    with pytest.raises(IdentityError):
        IdentityStore(inside).ensure_dir()
    assert not inside.exists()


# ---------- the loop, with a fake server ----------


class FakeTransport:
    """TEST DOUBLE for the server: answers with scripted responses, records requests."""

    def __init__(self, *answers: Response | Exception) -> None:
        self.answers = list(answers)
        self.requests: list[tuple[str, dict[str, Any], Optional[str]]] = []

    def post(self, path: str, body: dict[str, Any], credential: Optional[str] = None,
             timeout_s: Optional[float] = None) -> Response:
        self.requests.append((path, body, credential))
        answer = self.answers.pop(0) if self.answers else Response(200, {"status": "online"}, None)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _ok() -> Response:
    return Response(200, {"status": "online"}, None)


def _err(status: int, code: str, retry_after: Optional[float] = None) -> Response:
    return Response(status, {"error": {"code": code, "message": "TEST_FIXTURE"}}, retry_after)


def _agent(tmp_path: Path, transport: FakeTransport, *, paired: bool = True, **config: Any) -> Agent:
    cfg = AgentConfig(state_dir=tmp_path / "state", **config)
    store = IdentityStore(cfg.state_dir)
    if paired:
        store.save(_identity())
    return Agent(cfg, store=store, transport=transport, hardware=lambda: dict(HARDWARE),  # type: ignore[arg-type]
                 live=lambda: LIVE)


class StopAfter(threading.Event):
    """A stop event that sets itself after ``n`` waits, so loops end without sleeping."""

    def __init__(self, n: int) -> None:
        super().__init__()
        self.remaining = n
        self.waits: list[float] = []

    def wait(self, timeout: Optional[float] = None) -> bool:
        self.waits.append(timeout or 0.0)
        self.remaining -= 1
        if self.remaining <= 0:
            self.set()
        return self.is_set()


def test_heartbeats_report_only_measured_values_and_no_hardware_id(tmp_path: Path) -> None:
    transport = FakeTransport()
    agent = _agent(tmp_path, transport)
    stop = StopAfter(3)
    assert agent.run(stop) == "stopped"
    beats = [body for path, body, _ in transport.requests if path == "/devices/self/heartbeat"]
    assert len(beats) == 3 and stop.waits == [30.0, 30.0, 30.0]
    body = beats[0]
    assert body["capabilities"] == ["heartbeat", "telemetry.cpu", "telemetry.uptime"]   # memory was not measured
    assert "memory_utilization_percent" not in body and body["cpu_utilization_percent"] == 10.0
    assert body["hardware"] == HARDWARE and "device_id" not in json.dumps(body)
    seqs = [b["seq"] for b in beats]
    assert seqs == sorted(seqs) and len(set(seqs)) == 3
    assert all(cred == CREDENTIAL for _, _, cred in transport.requests)
    # Stopping says goodbye, with a later sequence number.
    path, goodbye, _ = transport.requests[-1]
    assert path == "/devices/self/goodbye" and goodbye["seq"] > seqs[-1]


def test_sequence_numbers_keep_increasing_across_restarts(tmp_path: Path) -> None:
    first = FakeTransport()
    _agent(tmp_path, first).run(StopAfter(1))
    time.sleep(0.002)
    second = FakeTransport()
    restarted = Agent(AgentConfig(state_dir=tmp_path / "state"), transport=second,  # type: ignore[arg-type]
                      hardware=lambda: dict(HARDWARE), live=lambda: LIVE)
    restarted.run(StopAfter(1))
    assert second.requests[0][1]["seq"] > first.requests[-1][1]["seq"]


def test_revocation_stops_the_loop_without_retrying(tmp_path: Path) -> None:
    transport = FakeTransport(_ok(), _err(401, "device_authentication_required"))
    stop = StopAfter(100)
    assert _agent(tmp_path, transport).run(stop) == "revoked"
    assert [p for p, _, _ in transport.requests] == ["/devices/self/heartbeat"] * 2   # no goodbye, no retries


def test_malformed_refusal_stops_instead_of_spamming(tmp_path: Path) -> None:
    transport = FakeTransport(_err(422, "validation_error"))
    assert _agent(tmp_path, transport).run(StopAfter(100)) == "rejected"
    assert len(transport.requests) == 1


def test_network_failures_back_off_and_recover(tmp_path: Path) -> None:
    transport = FakeTransport(TransportError("down"), TransportError("down"), TransportError("down"), _ok())
    stop = StopAfter(5)
    agent = _agent(tmp_path, transport)
    agent.run(stop)
    first, second, third, after_success = stop.waits[:4]
    assert 1.6 <= first <= 2.4 and 3.2 <= second <= 4.8 and 6.4 <= third <= 9.6   # doubling, +/-20 % jitter
    assert after_success == 30.0 and agent.heartbeats_sent >= 1


def test_retry_after_and_the_backoff_cap_are_honoured(tmp_path: Path) -> None:
    transport = FakeTransport(_err(429, "heartbeat_too_frequent", retry_after=7), _err(503, "x", 10_000))
    stop = StopAfter(2)
    _agent(tmp_path, transport, max_backoff_s=60).run(stop)
    assert 7 <= stop.waits[0] <= 7.1 and stop.waits[1] == 60
    backoff = Backoff(300, rng=lambda: 1.0)
    assert max(backoff.next_delay() for _ in range(20)) == 300


def test_a_replay_refusal_moves_the_sequence_forward(tmp_path: Path) -> None:
    transport = FakeTransport(_err(409, "message_replayed"), _ok())
    agent = _agent(tmp_path, transport)
    agent.run(StopAfter(2))
    first, second = (body["seq"] for _, body, _ in transport.requests[:2])
    assert second >= first + 1000


def test_pending_device_keeps_waiting_quietly(tmp_path: Path) -> None:
    transport = FakeTransport(_err(403, "device_not_approved"), _err(403, "device_not_approved"))
    stop = StopAfter(2)
    assert _agent(tmp_path, transport).run(stop) == "stopped"
    assert stop.waits == [30.0, 30.0]


def test_stop_ends_the_loop_even_if_goodbye_cannot_be_sent(tmp_path: Path) -> None:
    transport = FakeTransport(_ok(), TransportError("server gone"))
    assert _agent(tmp_path, transport).run(StopAfter(1)) == "stopped"


def test_only_one_agent_can_run_per_state_folder(tmp_path: Path) -> None:
    agent = _agent(tmp_path, FakeTransport())
    with InstanceLock(tmp_path / "state"):
        with pytest.raises(AlreadyRunningError):
            agent.run(StopAfter(1))
    assert agent.run(StopAfter(1)) == "stopped"      # released when the holder exits


def test_the_agent_never_asks_for_or_runs_commands(tmp_path: Path) -> None:
    transport = FakeTransport()
    _agent(tmp_path, transport).run(StopAfter(3))
    assert {path for path, _, _ in transport.requests} <= {"/devices/self/heartbeat", "/devices/self/goodbye"}
    source = "".join(p.read_text() for p in (Path(__file__).resolve().parents[1] / "aether_agent").glob("*.py"))
    assert "actions/next" not in source and "os.system" not in source and "shell=True" not in source


# ---------- pairing ----------


def test_claim_saves_a_pending_identity(tmp_path: Path) -> None:
    transport = FakeTransport(Response(201, {"device_id": str(DEVICE), "credential": CREDENTIAL,
                                             "confirmation_code": "123456",
                                             "approval_expires_at_utc": "2000-01-01T00:10:00Z"}, None))
    agent = _agent(tmp_path, transport, paired=False)
    claimed = agent.claim(" abcd-efgh-jkmn ")
    assert claimed.confirmation_code == "123456"
    assert transport.requests[0][1] == {"pairing_code": "ABCD-EFGH-JKMN"} and transport.requests[0][2] is None
    stored = agent.store.load()
    assert stored.state == "pending" and stored.device_id == DEVICE


def test_a_paired_computer_cannot_register_twice(tmp_path: Path) -> None:
    transport = FakeTransport()
    with pytest.raises(AgentError, match="already has an AETHER X identity"):
        _agent(tmp_path, transport).claim("ABCD-EFGH-JKMN")
    assert transport.requests == []


@pytest.mark.parametrize("answer,message", [
    (_err(400, "pairing_code_invalid"), "did not accept"), (_err(429, "rate_limited"), "Too many"),
    (TransportError("down"), "Could not reach")])
def test_failed_claims_save_nothing(tmp_path: Path, answer: Any, message: str) -> None:
    agent = _agent(tmp_path, FakeTransport(answer), paired=False)
    with pytest.raises(AgentError, match=message):
        agent.claim("ABCD-EFGH-JKMN")
    assert not agent.store.exists()


def test_bad_code_format_is_refused_locally(tmp_path: Path) -> None:
    transport = FakeTransport()
    with pytest.raises(AgentError):
        _agent(tmp_path, transport, paired=False).claim("123")
    assert transport.requests == []


def test_waiting_for_approval_ends_on_approval_or_rejection(tmp_path: Path) -> None:
    approved = _agent(tmp_path / "a", FakeTransport(_err(403, "device_not_approved"), _ok()), paired=False)
    approved.store.save(_identity("pending"))
    assert approved.wait_for_approval(StopAfter(10), poll_s=0) == "approved"
    assert approved.store.load().state == "paired"
    rejected = _agent(tmp_path / "b", FakeTransport(_err(401, "device_authentication_required")), paired=False)
    rejected.store.save(_identity("pending"))
    assert rejected.wait_for_approval(StopAfter(10), poll_s=0) == "rejected"


# ---------- transport ----------


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - a followed redirect would arrive here
        self.server.seen.append((self.path, dict(self.headers)))  # type: ignore[attr-defined]
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def do_POST(self) -> None:  # noqa: N802
        self.server.seen.append((self.path, dict(self.headers)))  # type: ignore[attr-defined]
        # Read the request body first, like a real server. Closing with unread
        # input makes Linux send a TCP reset, which can cut the reply short.
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        mode = self.server.mode  # type: ignore[attr-defined]
        if mode == "redirect":
            # 303 is the redirect urllib WOULD follow for a POST by default (as a GET).
            self.send_response(303)
            self.send_header("Location", "/steal")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = b'{"status":"online"}' if mode == "ok" else b'{"x":"' + b"a" * (MAX_RESPONSE_BYTES + 10) + b'"}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def local_server() -> Iterator[Any]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.seen, server.mode = [], "ok"  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


def test_transport_sends_the_credential_only_in_the_header(local_server: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")    # must be ignored
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    transport = Transport(f"http://127.0.0.1:{local_server.server_address[1]}", 5)
    reply = transport.post("/devices/self/heartbeat", {"seq": 1}, CREDENTIAL)
    assert reply.status == 200 and reply.body == {"status": "online"}
    path, headers = local_server.seen[0]
    assert path == "/api/v1/devices/self/heartbeat" and headers["Authorization"] == f"Bearer {CREDENTIAL}"
    assert headers["User-Agent"].startswith("aether-x-agent/")


def test_transport_never_follows_redirects(local_server: Any) -> None:
    local_server.mode = "redirect"
    reply = Transport(f"http://127.0.0.1:{local_server.server_address[1]}", 5).post("/x", {}, CREDENTIAL)
    assert reply.status == 303 and [path for path, _ in local_server.seen] == ["/api/v1/x"]


def test_transport_refuses_oversized_responses(local_server: Any) -> None:
    local_server.mode = "huge"
    with pytest.raises(TransportError, match="too large"):
        Transport(f"http://127.0.0.1:{local_server.server_address[1]}", 5).post("/x", {})


def test_transport_reports_an_unreachable_server_without_details() -> None:
    with pytest.raises(TransportError) as info:
        Transport("http://127.0.0.1:1", 2).post("/x", {}, CREDENTIAL)
    assert CREDENTIAL not in str(info.value)


# ---------- collector ----------


def test_collector_reads_this_machine_without_inventing_values() -> None:
    report = hardware_report()
    assert report["os_family"] == os_family()
    assert set(report) <= {"os_family", "os_version", "architecture", "cpu_model", "cpu_logical_count",
                           "cpu_physical_count", "memory_total_bytes"}
    assert "gpu" not in json.dumps(report).lower()
    assert hardware_report.__module__ == "aether_agent.collector"


def test_unsupported_os_is_refused() -> None:
    with pytest.raises(RuntimeError):
        hardware_report("sunos5")
