"""Section 8A: the Windows validation tool. On macOS and Linux it must skip
the Windows-only checks and still exercise the failure handling; on the
Windows CI runner (no GPU) the DPAPI and lock checks run for real. Either
way it must never touch the real agent folder or print a credential."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from tools import windows_validation as tool

posix_only = pytest.mark.skipif(os.name != "posix", reason="runs a POSIX shell script")
windows_only = pytest.mark.skipif(os.name != "nt", reason="needs the real Win32 API")


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE", "LOCALAPPDATA", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(home))
    return home


def _by_id(report: dict) -> dict[str, dict]:
    return {check["id"]: check for check in report["checks"]}


def _fake_smi(folder: Path, rows: str) -> Path:
    fake = folder / "nvidia-smi"           # TEST DOUBLE: a real process standing in for the driver
    fake.write_text(f'#!/bin/sh\nprintf "{rows}"\n')
    fake.chmod(0o755)
    return fake


def test_the_report_never_contains_a_credential_and_leaves_the_agent_folder_alone(
        isolated_home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = tool.main([])
    out = capsys.readouterr().out
    report = json.loads(out)
    assert tool.SYNTHETIC_CREDENTIAL not in out and "credential_protected" not in out
    assert str(isolated_home) not in out                       # no user-name path in a shareable report
    assert list(isolated_home.iterdir()) == []                 # nothing created in the real state folder
    checks = _by_id(report)
    assert checks["existing_pairing"]["credential_present"] is False
    assert checks["gpu_missing_driver"]["status"] == checks["gpu_failing_driver"]["status"] == "pass"
    assert checks["instance_lock"]["status"] == "pass"
    assert code == (1 if any(c["status"] == "fail" for c in report["checks"]) else 0)


@pytest.mark.skipif(sys.platform.startswith("win"), reason="checks the non-Windows labelling")
def test_off_windows_the_physical_checks_are_marked_pending() -> None:
    report = tool.run()
    checks = _by_id(report)
    assert report["source"].startswith("not a Windows PC")
    assert checks["hardware"]["status"] == checks["credential_dpapi"]["status"] == "skip"
    assert not any(c["status"] == "fail" for c in report["checks"])


@posix_only
def test_a_driver_reading_is_compared_with_the_agents(tmp_path: Path) -> None:
    fake = _fake_smi(tmp_path, "NVIDIA GeForce RTX 4060 Ti TEST_FIXTURE, 8188, 7000, 3, 40, 15.2\\n")
    checks = _by_id(tool.run(fake))
    assert checks["gpu_query"]["status"] == "pass"
    assert checks["gpu_agent_matches_driver"]["status"] == "pass"
    assert checks["gpu_expected_model"]["status"] == "info"


@posix_only
def test_a_driver_that_fails_is_reported_as_a_failure(tmp_path: Path) -> None:
    fake = tmp_path / "nvidia-smi"
    fake.write_text("#!/bin/sh\necho 'NVIDIA-SMI has failed' >&2\nexit 9\n")
    fake.chmod(0o755)
    checks = _by_id(tool.run(fake))
    assert checks["gpu_query"]["status"] == "fail"


def test_without_a_driver_the_agent_must_report_no_gpu(monkeypatch: pytest.MonkeyPatch) -> None:
    checks = tool.check_gpu(None)
    assert [c["id"] for c in checks] == ["gpu_driver", "gpu_none_reported"]
    assert checks[1]["status"] == ("pass" if tool.nvidia_smi_path() is None else "fail")


def test_store_python_is_flagged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tool.sys, "executable",
                        r"C:\Users\x\AppData\Local\Microsoft\WindowsApps\python3.14.exe")
    assert tool.check_python()["status"] == "fail"


def test_a_venv_made_from_store_python_is_flagged_too(monkeypatch: pytest.MonkeyPatch) -> None:
    # The procedure uses a venv: its own python.exe hides where the base interpreter lives.
    monkeypatch.setattr(tool.sys, "executable", r"C:\northflint\backend\.venv\Scripts\python.exe")
    monkeypatch.setattr(tool.sys, "base_prefix",
                        r"C:\Program Files\WindowsApps\PythonSoftwareFoundation.Python.3.14_3.14.10.0_x64__q")
    assert tool.check_python()["status"] == "fail"


def test_python_from_python_org_is_not_flagged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tool.sys, "executable", r"C:\northflint\backend\.venv\Scripts\python.exe")
    monkeypatch.setattr(tool.sys, "base_prefix", r"C:\Users\x\AppData\Local\Programs\Python\Python314")
    monkeypatch.setattr(tool.sys, "_base_executable",
                        r"C:\Users\x\AppData\Local\Programs\Python\Python314\python.exe", raising=False)
    assert tool.check_python()["status"] == "info"


@windows_only
def test_on_windows_dpapi_and_the_lock_are_checked_for_real() -> None:
    checks = _by_id(tool.run())
    assert checks["credential_dpapi"]["status"] == "pass"
    assert checks["instance_lock"]["status"] == "pass"
    assert checks["hardware"]["status"] == "pass"
    assert checks["hardware"]["report"]["os_family"] == "windows"
