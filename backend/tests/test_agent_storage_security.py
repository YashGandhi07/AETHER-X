"""Agent-side security invariants: where the credential may live, and where
it may be sent.

Credentials here are SYNTHETIC TEST FIXTURES in pytest's temporary folders
(outside the repository); the server is a TEST DOUBLE that records every
request, so a test can prove a credential was never sent.
"""

from __future__ import annotations

import os
import stat
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import pytest

from aether_agent.collector import LiveReading
from aether_agent.config import AgentConfig
from aether_agent.identity import Identity, IdentityError, IdentityStore
from aether_agent.lifecycle import Agent, AgentError
from aether_agent.transport import Response

from .tls_fixtures import FixtureCA

CREDENTIAL = "aetherdev_" + "S" * 43            # synthetic
PAIRED_SERVER = "http://127.0.0.1:8000"
OTHER_SERVER = "http://127.0.0.1:9999"


def _identity(server: str = PAIRED_SERVER, state: str = "paired") -> Identity:
    return Identity(device_id=uuid.UUID("00000000-0000-4000-8000-0000000000bb"), server_url=server,
                    state=state, claimed_at=datetime(2000, 1, 1, tzinfo=timezone.utc),  # type: ignore[arg-type]
                    credential=CREDENTIAL)


class RecordingTransport:
    """TEST DOUBLE server: records every request and answers 200. Any request
    also sets ``stop``, so an agent that wrongly sends one ends its loop and the
    test fails at once instead of hanging."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, Optional[str]]] = []
        self.stop = threading.Event()

    def post(self, path: str, body: dict[str, Any], credential: Optional[str] = None,
             timeout_s: Optional[float] = None) -> Response:
        self.requests.append((path, credential))
        self.stop.set()
        return Response(200, {"status": "online"}, None)


def _agent(state_dir: Path, server: str, transport: RecordingTransport, ca_file: Optional[Path] = None) -> Agent:
    config = AgentConfig(server_url=server, state_dir=state_dir, tls_ca_file=ca_file)
    return Agent(config, transport=transport,  # type: ignore[arg-type]
                 hardware=lambda: {"os_family": "macos", "os_version": "TEST_FIXTURE", "architecture": "x"},
                 live=lambda: LiveReading(None, None, None))


# ---------- the credential is only sent to the server it was issued by ----------


def test_run_refuses_a_server_other_than_the_paired_one(tmp_path: Path) -> None:
    IdentityStore(tmp_path / "state").save(_identity(PAIRED_SERVER))
    transport = RecordingTransport()
    with pytest.raises(AgentError, match="belongs to http://127.0.0.1:8000"):
        _agent(tmp_path / "state", OTHER_SERVER, transport).run(transport.stop)
    assert transport.requests == []


def test_approval_wait_refuses_a_server_other_than_the_paired_one(tmp_path: Path) -> None:
    IdentityStore(tmp_path / "state").save(_identity(PAIRED_SERVER, state="pending"))
    transport = RecordingTransport()
    with pytest.raises(AgentError, match="belongs to http://127.0.0.1:8000"):
        _agent(tmp_path / "state", OTHER_SERVER, transport).wait_for_approval(transport.stop, 1, 0)
    assert transport.requests == []


def test_same_host_other_port_or_spelling_is_another_server(tmp_path: Path) -> None:
    IdentityStore(tmp_path / "state").save(_identity("http://127.0.0.1:8000"))
    ca_file = FixtureCA(tmp_path / "pki").file                # https needs a CA; any will do here
    for other in ("http://localhost:8000", "http://127.0.0.1:8001", "https://127.0.0.1:8000"):
        transport = RecordingTransport()
        with pytest.raises(AgentError, match="belongs to"):
            _agent(tmp_path / "state", other, transport, ca_file if other.startswith("https") else None
                   ).run(transport.stop)
        assert transport.requests == []


def test_claim_sends_no_credential_and_saves_the_server_it_used(tmp_path: Path) -> None:
    class ClaimTransport(RecordingTransport):
        def post(self, path: str, body: dict[str, Any], credential: Optional[str] = None,
                 timeout_s: Optional[float] = None) -> Response:
            self.requests.append((path, credential))
            return Response(201, {"device_id": "00000000-0000-4000-8000-0000000000cc", "credential": CREDENTIAL,
                                  "confirmation_code": "123456", "approval_expires_at_utc": "2000-01-01T00:10:00Z"},
                            None)

    transport = ClaimTransport()
    agent = _agent(tmp_path / "state", OTHER_SERVER, transport)
    agent.claim("ABCD-EFGH-JKMN")
    assert transport.requests == [("/devices/pair/claim", None)]
    assert agent.store.load().server_url == OTHER_SERVER


# ---------- where the credential may live ----------


def test_a_symlinked_state_folder_is_refused(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(IdentityError, match="real folder"):
        IdentityStore(link).save(_identity())
    assert list(real.iterdir()) == []                 # nothing was written through the link


def test_a_file_in_place_of_the_state_folder_is_refused(tmp_path: Path) -> None:
    (tmp_path / "state").write_text("not a folder")
    with pytest.raises((IdentityError, FileExistsError, NotADirectoryError)):
        IdentityStore(tmp_path / "state").save(_identity())


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
@pytest.mark.parametrize("mode", [0o755, 0o777, 0o750, 0o711])
def test_a_loose_state_folder_is_tightened_to_owner_only(tmp_path: Path, mode: int) -> None:
    state = tmp_path / "state"
    state.mkdir()
    os.chmod(state, mode)
    IdentityStore(state).save(_identity())
    assert stat.S_IMODE(os.stat(state).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(state / "credential.json").st_mode) == 0o600


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
@pytest.mark.parametrize("mode", [0o640, 0o604, 0o660, 0o666, 0o700])
def test_a_credential_readable_by_others_is_never_used(tmp_path: Path, mode: int) -> None:
    store = IdentityStore(tmp_path / "state")
    store.save(_identity())
    os.chmod(store.path, mode)
    transport = RecordingTransport()
    agent = _agent(tmp_path / "state", PAIRED_SERVER, transport)
    if mode & 0o077:
        assert agent.run(threading.Event()) == "not_paired"   # refused, so never sent anywhere
        assert transport.requests == []
    else:                                                   # 0o700 has no group/other bits: still owner-only
        assert store.load().credential == CREDENTIAL


def test_a_new_state_folder_is_created_owner_only(tmp_path: Path) -> None:
    old_umask = os.umask(0o000)                             # even with a permissive umask
    try:
        IdentityStore(tmp_path / "a" / "b" / "state").save(_identity())
    finally:
        os.umask(old_umask)
    state = tmp_path / "a" / "b" / "state"
    assert stat.S_IMODE(os.stat(state).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(state / "credential.json").st_mode) == 0o600
