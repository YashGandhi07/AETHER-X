"""Windows support for the desktop agent.

Most tests run everywhere with a test-double sealer. The ``windows_only``
ones exercise the real Win32 calls and run in the Windows CI job; on macOS
and Linux they are skipped.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from aether_agent.collector import hardware_report
from aether_agent.config import default_state_dir
from aether_agent.identity import Identity, IdentityError, IdentityStore
from aether_agent.lifecycle import AlreadyRunningError, InstanceLock

CREDENTIAL = "aetherdev_" + "W" * 43            # synthetic
windows_only = pytest.mark.skipif(os.name != "nt", reason="needs the real Win32 API")


def _identity() -> Identity:
    return Identity(device_id=uuid.UUID("00000000-0000-4000-8000-0000000000dd"), server_url="http://127.0.0.1:8000",
                    state="paired", claimed_at=datetime(2000, 1, 1, tzinfo=timezone.utc), credential=CREDENTIAL)


class ReversingSealer:
    """TEST DOUBLE for DPAPI: reversible, and fails like DPAPI on foreign data."""

    scheme = "dpapi-user"

    def seal(self, data: bytes) -> bytes:
        return b"sealed:" + data[::-1]

    def unseal(self, data: bytes) -> bytes:
        if not data.startswith(b"sealed:"):
            raise ValueError("not decryptable by this Windows user")
        return data[len(b"sealed:"):][::-1]


# ---------- state folder ----------


def test_windows_state_folder_is_per_user_local_app_data() -> None:
    folder = default_state_dir({"LOCALAPPDATA": r"C:\Users\TEST_FIXTURE\AppData\Local"}, platform="win32")
    assert str(folder).endswith("AETHER X Agent") and "TEST_FIXTURE" in str(folder)


def test_a_junction_state_folder_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = tmp_path / "state"
    monkeypatch.setattr(Path, "is_junction", lambda self: self == state)
    with pytest.raises(IdentityError, match="junction"):
        IdentityStore(state).save(_identity())


# ---------- the credential is sealed on Windows ----------


def test_sealed_credential_round_trips_and_is_never_stored_in_plain_text(tmp_path: Path) -> None:
    store = IdentityStore(tmp_path / "state", sealer=ReversingSealer())
    store.save(_identity())
    raw = store.path.read_text(encoding="utf-8")
    assert CREDENTIAL not in raw and "credential_protected" in raw and '"credential"' not in raw
    assert store.load().credential == CREDENTIAL


def test_a_plain_credential_is_refused_where_sealing_is_required(tmp_path: Path) -> None:
    IdentityStore(tmp_path / "state").save(_identity())           # plain format, as on macOS/Linux
    with pytest.raises(IdentityError, match="not encrypted for this Windows user"):
        IdentityStore(tmp_path / "state", sealer=ReversingSealer()).load()


def test_a_plain_credential_is_refused_even_next_to_a_valid_sealed_one(tmp_path: Path) -> None:
    store = IdentityStore(tmp_path / "state", sealer=ReversingSealer())
    store.save(_identity())
    record = json.loads(store.path.read_text(encoding="utf-8"))
    store.path.write_text(json.dumps({**record, "credential": CREDENTIAL}), encoding="utf-8")
    with pytest.raises(IdentityError, match="not encrypted for this Windows user"):
        store.load()


def test_a_sealed_credential_is_refused_where_it_cannot_be_unsealed(tmp_path: Path) -> None:
    IdentityStore(tmp_path / "state", sealer=ReversingSealer()).save(_identity())
    with pytest.raises(IdentityError, match="encrypted on Windows"):
        IdentityStore(tmp_path / "state").load()


@pytest.mark.parametrize("protected", [
    {"scheme": "dpapi-user", "data": "c2VhbGVk"},                 # another user's or computer's ciphertext
    {"scheme": "dpapi-user", "data": "not base64!"},
    {"scheme": "something-else", "data": "c2VhbGVkOg=="},
    "not an object",
])
def test_a_credential_this_user_cannot_decrypt_is_refused(tmp_path: Path, protected: Any) -> None:
    store = IdentityStore(tmp_path / "state", sealer=ReversingSealer())
    store.save(_identity())
    record = json.loads(store.path.read_text(encoding="utf-8"))
    record["credential_protected"] = protected
    store.path.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(IdentityError, match="forget and pair again"):
        store.load()


# ---------- the real Win32 calls (Windows CI) ----------


@windows_only
def test_dpapi_round_trip_and_tampering() -> None:
    from aether_agent import windows

    sealed = windows.protect(b"TEST_FIXTURE secret")
    assert b"TEST_FIXTURE" not in sealed and windows.unprotect(sealed) == b"TEST_FIXTURE secret"
    with pytest.raises(windows.DpapiError):
        windows.unprotect(sealed[:-8] + bytes(8))


@windows_only
def test_the_default_store_on_windows_encrypts_with_dpapi(tmp_path: Path) -> None:
    store = IdentityStore(tmp_path / "state")
    assert store.sealer is not None and store.sealer.scheme == "dpapi-user"
    store.save(_identity())
    assert CREDENTIAL not in store.path.read_text(encoding="utf-8")
    assert store.load().credential == CREDENTIAL


@windows_only
def test_windows_lock_allows_one_agent_and_is_released(tmp_path: Path) -> None:
    with InstanceLock(tmp_path):
        with pytest.raises(AlreadyRunningError):
            with InstanceLock(tmp_path):
                pass
    with InstanceLock(tmp_path):                 # released on exit
        pass


@windows_only
def test_windows_hardware_report_names_the_cpu() -> None:
    report = hardware_report()
    assert report["os_family"] == "windows" and report["os_version"].startswith("Windows")
    assert report.get("cpu_model") and "Family" not in report["cpu_model"]


def test_sliced_stop_event_times_out_and_wakes_when_set() -> None:
    from aether_agent.windows import SlicedStopEvent

    stop = SlicedStopEvent()
    assert stop.wait(0.05) is False
    threading.Timer(0.1, stop.set).start()
    started = time.monotonic()
    assert stop.wait(10) is True and time.monotonic() - started < 2
