"""Windows support and NVIDIA GPU readings for the desktop agent.

Most tests run everywhere with test doubles (a fake sealer, a fake
nvidia-smi). The ``windows_only`` ones exercise the real Win32 calls and run
in the Windows CI job; on macOS and Linux they are skipped. None of them talk
to a real GPU.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import pytest

from aether_agent.collector import LiveReading, hardware_report
from aether_agent.config import AgentConfig, default_state_dir
from aether_agent.gpu import QUERY_FIELDS, GpuReading, nvidia_smi_path, parse_query_output, read_nvidia_gpus
from aether_agent.identity import Identity, IdentityError, IdentityStore
from aether_agent.lifecycle import Agent, AlreadyRunningError, InstanceLock
from aether_agent.transport import Response

CREDENTIAL = "aetherdev_" + "W" * 43            # synthetic
windows_only = pytest.mark.skipif(os.name != "nt", reason="needs the real Win32 API")
posix_only = pytest.mark.skipif(os.name != "posix", reason="runs a POSIX shell script")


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
    IdentityStore(tmp_path / "state", sealer=None).save(_identity())     # plain format, as on macOS/Linux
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
        IdentityStore(tmp_path / "state", sealer=None).load()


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


# ---------- NVIDIA GPU readings ----------


def test_nvidia_smi_is_only_taken_from_the_driver_install_locations() -> None:
    def present(*names: str) -> Any:
        return lambda path: path in {Path(name) for name in names}      # Path compares per OS rules

    env = {"SystemRoot": r"C:\Windows", "ProgramFiles": r"C:\Program Files"}
    system32 = str(Path(r"C:\Windows") / "System32" / "nvidia-smi.exe")
    nvsmi = str(Path(r"C:\Program Files") / "NVIDIA Corporation" / "NVSMI" / "nvidia-smi.exe")
    assert str(nvidia_smi_path("win32", env, present(system32, nvsmi))) == system32
    assert str(nvidia_smi_path("win32", env, present(nvsmi))) == nvsmi
    assert nvidia_smi_path("win32", env, present()) is None
    assert nvidia_smi_path("linux", {}, present("/usr/bin/nvidia-smi")) == Path("/usr/bin/nvidia-smi")
    assert nvidia_smi_path("darwin", {}, lambda path: True) is None


def test_driver_output_is_parsed_and_unavailable_values_are_left_out() -> None:
    output = ("NVIDIA GeForce TEST_FIXTURE, 8192, 6144, 12, 45, 30.50\n"
              "NVIDIA TEST_FIXTURE Laptop, 4096, [N/A], [Not Supported], 50, [N/A]\n")
    first, second = parse_query_output(output)
    assert first == GpuReading("NVIDIA GeForce TEST_FIXTURE", 8 * 1024 ** 3, 6 * 1024 ** 3, 12.0, 45.0, 30.5)
    assert second == GpuReading("NVIDIA TEST_FIXTURE Laptop", 4 * 1024 ** 3, None, None, 50.0, None)
    assert second.as_report() == {"vendor": "nvidia", "name": "NVIDIA TEST_FIXTURE Laptop",
                                  "memory_total_bytes": 4 * 1024 ** 3, "temperature_c": 50.0}


@pytest.mark.parametrize("line, expected", [
    ("GPU, 8192, 9000, 12, 45, 30", {"memory_free_bytes": None}),          # more free than total
    ("GPU, 8192, 6144, 150, 45, 30", {"utilization_percent": None}),
    ("GPU, 8192, 6144, 12, 900, 30", {"temperature_c": None}),
    ("GPU, 8192, 6144, 12, 45, nan", {"power_draw_w": None}),
    ("GPU, 8192, 6144, 12, 45, inf", {"power_draw_w": None}),
])
def test_implausible_values_are_dropped_not_clamped(line: str, expected: dict[str, Any]) -> None:
    (reading,) = parse_query_output(line)
    for key, value in expected.items():
        assert getattr(reading, key) == value


def test_malformed_rows_are_skipped_and_the_count_is_capped() -> None:
    rows = ["not, enough", ", 8192, 6144, 12, 45, 30", "\x07, 1, 1, 1, 1, 1"] + ["GPU, 8192, 6144, 12, 45, 30"] * 20
    assert len(parse_query_output("\n".join(rows))) == 8


class FakeRun:
    def __init__(self, result: Any) -> None:
        self.result, self.calls = result, []

    def __call__(self, args: list[str], **kwargs: Any) -> Any:
        self.calls.append((args, kwargs))
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


def test_nvidia_smi_gets_only_the_fixed_read_only_query() -> None:
    run = FakeRun(subprocess.CompletedProcess([], 0, "GPU, 8192, 6144, 12, 45, 30\n", ""))
    assert len(read_nvidia_gpus(Path("/usr/bin/nvidia-smi"), run=run)) == 1
    (args, kwargs), = run.calls
    assert args == [str(Path("/usr/bin/nvidia-smi")), f"--query-gpu={','.join(QUERY_FIELDS)}", "--format=csv,noheader,nounits"]
    assert kwargs["timeout"] and "shell" not in kwargs and kwargs["stdin"] == subprocess.DEVNULL


@pytest.mark.parametrize("result", [
    subprocess.CompletedProcess([], 9, "", "NVIDIA-SMI has failed"),
    subprocess.TimeoutExpired("nvidia-smi", 5),
    FileNotFoundError(),
])
def test_a_failing_driver_query_reports_no_gpus(result: Any) -> None:
    assert read_nvidia_gpus(Path("/usr/bin/nvidia-smi"), run=FakeRun(result)) == []


def test_driver_output_is_decoded_as_utf8_and_never_raises() -> None:
    # Section 8A: not the console code page, and an undecodable byte is replaced, not raised.
    run = FakeRun(subprocess.CompletedProcess([], 0, "", ""))
    read_nvidia_gpus(Path("/usr/bin/nvidia-smi"), run=run)
    (_, kwargs), = run.calls
    assert kwargs["encoding"] == "utf-8" and kwargs["errors"] == "replace"


@posix_only
def test_undecodable_bytes_from_a_real_process_do_not_stop_the_reading(tmp_path: Path) -> None:
    # Regression (Section 8A): one invalid byte raised UnicodeDecodeError, which escaped the
    # heartbeat loop and stopped the agent. TEST DOUBLE: a real process standing in for nvidia-smi.
    fake = tmp_path / "nvidia-smi"
    fake.write_bytes(b'#!/bin/sh\nprintf "TEST_FIXTURE GPU \\377, 8192, 6144, 12, 45, 30\\n"\n')
    fake.chmod(0o755)
    (reading,) = read_nvidia_gpus(fake)
    assert reading.name == "TEST_FIXTURE GPU" and reading.memory_total_bytes == 8 * 1024 ** 3


def test_gpu_capability_and_readings_go_out_only_when_measured(tmp_path: Path) -> None:
    gpu = GpuReading("TEST_FIXTURE GPU", memory_total_bytes=8 * 1024 ** 3)
    assert "telemetry.gpu" not in LiveReading(1.0, 2.0, 3.0).capabilities()
    assert "telemetry.gpu" in LiveReading(1.0, 2.0, 3.0, gpus=(gpu,)).capabilities()

    sent: list[dict[str, Any]] = []

    class Transport:
        def post(self, path: str, body: dict[str, Any], credential: Optional[str] = None,
                 timeout_s: Optional[float] = None) -> Response:
            sent.append(body)
            return Response(200, {}, None)

    agent = Agent(AgentConfig(state_dir=tmp_path / "state"), transport=Transport(),  # type: ignore[arg-type]
                  hardware=lambda: {"os_family": "windows", "os_version": "TEST_FIXTURE", "architecture": "x"},
                  live=lambda: LiveReading(1.0, 2.0, 3.0, gpus=(gpu,)))
    agent._heartbeat(_identity())
    assert sent[0]["gpus"] == [{"vendor": "nvidia", "name": "TEST_FIXTURE GPU", "memory_total_bytes": 8 * 1024 ** 3}]


# ---------- probe ----------


def test_probe_reads_this_computer_without_contacting_a_server(monkeypatch: pytest.MonkeyPatch,
                                                                capsys: pytest.CaptureFixture[str]) -> None:
    from aether_agent import __main__ as cli

    def no_network(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("probe must not contact a server")

    monkeypatch.setattr(cli, "Agent", no_network)
    monkeypatch.setattr(cli, "live_reading", lambda: LiveReading(5.0, 6.0, 7.0))
    assert cli.main(["probe"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["hardware"]["os_family"] in ("macos", "windows", "linux")
    assert printed["gpus"] == [] and "telemetry.gpu" not in printed["capabilities"]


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
