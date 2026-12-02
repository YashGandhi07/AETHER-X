"""Section 8A: read-only checks of the NORTHFLINT agent on a real Windows PC.

Run it on the PC, from ``backend/`` (procedure: docs/validation/WINDOWS_8A.md):

    .venv\\Scripts\\python -m tools.windows_validation --out 8a-report.json

It records what it observes on this computer, labelled as such:

* the Python and Windows versions it runs under;
* the agent's own readings (CPU, memory, uptime, NVIDIA GPUs) and how long they take;
* nvidia-smi's fixed read-only query run directly, compared with what the agent parsed;
* the credential store (DPAPI) and the single-instance lock, in a temporary
  folder with a synthetic credential that is deleted afterwards;
* failure handling with real processes: a missing driver and a driver command that fails.

It never reads, changes or prints the real credential (it only says whether
one exists), never contacts a server, sends nothing anywhere, and never
changes GPU, power, clock, firewall or network settings. It does not load the
GPU. Comparisons with Task Manager stay manual and are listed as such.
On macOS or Linux the Windows-only checks are reported as skipped.
"""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from aether_agent.collector import hardware_report, live_reading
from aether_agent.config import default_state_dir
from aether_agent.gpu import QUERY_FIELDS, TIMEOUT_S, nvidia_smi_path, parse_query_output, read_nvidia_gpus
from aether_agent.identity import CREDENTIAL_FILE, CREDENTIAL_PREFIX, Identity, IdentityStore
from aether_agent.lifecycle import AlreadyRunningError, InstanceLock

REPORT_VERSION = 1
SYNTHETIC_CREDENTIAL = CREDENTIAL_PREFIX + "S" * 43     # TEST FIXTURE: never a real credential
EXPECTED_GPU = "4060 Ti"

Check = dict[str, Any]


def _check(check_id: str, status: str, detail: str, **data: Any) -> Check:
    """status: pass, fail, info (recorded, nothing to judge), skip or manual."""
    return {"id": check_id, "status": status, "detail": detail, **data}


def _timed(read: Callable[[], Any]) -> tuple[Any, float]:
    start = time.perf_counter()
    value = read()
    return value, round(time.perf_counter() - start, 3)


def check_python() -> Check:
    # A venv made from the Store Python has its own python.exe, so check where its base lives too.
    places = (sys.executable, sys.base_prefix, getattr(sys, "_base_executable", "") or "")
    store_python = any("WindowsApps" in place or "PythonSoftwareFoundation.Python" in place for place in places)
    return _check("python", "fail" if store_python else "info",
                  "Microsoft Store Python redirects %LOCALAPPDATA%; use Python from python.org"
                  if store_python else "interpreter recorded",
                  version=platform.python_version(), implementation=platform.python_implementation())


def check_hardware(windows: bool) -> Check:
    report, seconds = _timed(hardware_report)
    complete = all(key in report for key in ("cpu_model", "cpu_logical_count", "memory_total_bytes"))
    if not windows:
        return _check("hardware", "skip", "not Windows: the Windows readings need the Windows PC", report=report)
    ok = report.get("os_family") == "windows" and complete
    return _check("hardware", "pass" if ok else "fail",
                  "compare cpu_model, counts and memory with Task Manager > Performance (manual)",
                  seconds=seconds, report=report)


def check_live_reading() -> Check:
    reading, seconds = _timed(live_reading)
    values = {"cpu_utilization_percent": reading.cpu_utilization_percent,
              "memory_utilization_percent": reading.memory_utilization_percent, "uptime_s": reading.uptime_s}
    missing = [key for key, value in values.items() if value is None]
    # 0.5 s CPU window plus at most one driver query (5 s timeout).
    ok = not missing and seconds < 0.5 + TIMEOUT_S + 1
    return _check("live_reading", "pass" if ok else "fail",
                  f"missing: {', '.join(missing)}" if missing else "CPU, memory and uptime read",
                  seconds=seconds, values=values, gpus=[gpu.as_report() for gpu in reading.gpus],
                  capabilities=reading.capabilities())


def _run_query(path: Path, fields: str) -> tuple[Optional[subprocess.CompletedProcess[str]], float, str]:
    """The same kind of read-only query the agent sends, run directly."""
    windows = sys.platform.startswith("win")
    start = time.perf_counter()
    try:
        result = subprocess.run([str(path), f"--query-gpu={fields}", "--format=csv,noheader,nounits"],
                                capture_output=True, text=True, encoding="utf-8", errors="replace",
                                timeout=TIMEOUT_S, check=False, stdin=subprocess.DEVNULL,
                                creationflags=subprocess.CREATE_NO_WINDOW if windows else 0)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, round(time.perf_counter() - start, 3), type(exc).__name__
    return result, round(time.perf_counter() - start, 3), ""


def check_gpu(smi_path: Optional[Path]) -> list[Check]:
    if smi_path is None:
        agent = read_nvidia_gpus()
        return [_check("gpu_driver", "info", "no nvidia-smi at the driver's standard locations; "
                                             "the agent must then report no GPU"),
                _check("gpu_none_reported", "pass" if agent == [] else "fail",
                       "agent reported no GPU" if agent == [] else "agent reported a GPU without a driver")]
    direct, seconds, error = _run_query(smi_path, ",".join(QUERY_FIELDS))
    if direct is None or direct.returncode != 0:
        return [_check("gpu_query", "fail", f"nvidia-smi query failed ({error or direct.returncode})",
                       path=str(smi_path), seconds=seconds)]
    driver, _, _ = _run_query(smi_path, "driver_version")
    expected = parse_query_output(direct.stdout)
    agent = read_nvidia_gpus(smi_path)
    # Memory use, load, temperature and power change between the two reads; the static fields must not.
    same = [(g.name, g.memory_total_bytes) for g in agent] == [(g.name, g.memory_total_bytes) for g in expected]
    return [
        _check("gpu_query", "pass" if seconds < TIMEOUT_S else "fail", "nvidia-smi answered the read-only query",
               path=str(smi_path), seconds=seconds, raw_rows=direct.stdout.strip().splitlines(),
               driver_version=driver.stdout.strip() if driver is not None and driver.returncode == 0 else None),
        _check("gpu_agent_matches_driver", "pass" if same and agent else "fail",
               "the agent's GPU names and total memory match nvidia-smi; compare load, temperature "
               "and power with Task Manager > GPU (manual)", agent=[g.as_report() for g in agent]),
        _check("gpu_expected_model", "info" if any(EXPECTED_GPU in g.name for g in agent) else "manual",
               f"looked for '{EXPECTED_GPU}' in the GPU names", names=[g.name for g in agent]),
    ]


def check_failure_handling(scratch: Path) -> list[Check]:
    missing = read_nvidia_gpus(scratch / "missing-nvidia-smi.exe")
    # A real process that rejects the query options and exits with an error.
    failing = read_nvidia_gpus(Path(sys.executable))
    return [_check("gpu_missing_driver", "pass" if missing == [] else "fail",
                   "a missing driver executable gives no GPU, no error"),
            _check("gpu_failing_driver", "pass" if failing == [] else "fail",
                   "a driver command that exits with an error gives no GPU, no error")]


def check_credential_store(scratch: Path, windows: bool) -> Check:
    if not windows:
        return _check("credential_dpapi", "skip", "not Windows: DPAPI needs the Windows PC")
    store = IdentityStore(scratch / "state")
    store.ensure_dir()
    identity = Identity(device_id=uuid.UUID(int=0x8A), server_url="http://127.0.0.1:8000", state="paired",
                        claimed_at=datetime(2000, 1, 1, tzinfo=timezone.utc), credential=SYNTHETIC_CREDENTIAL)
    store.save(identity)
    raw = (scratch / "state" / CREDENTIAL_FILE).read_text(encoding="utf-8")
    sealed = SYNTHETIC_CREDENTIAL not in raw and "credential_protected" in json.loads(raw)
    ok = sealed and store.load().credential == SYNTHETIC_CREDENTIAL
    return _check("credential_dpapi", "pass" if ok else "fail",
                  "a synthetic credential is stored DPAPI-encrypted and reads back (temporary folder)")


def check_instance_lock(scratch: Path) -> Check:
    folder = scratch / "lock"
    folder.mkdir()
    with InstanceLock(folder):
        try:
            with InstanceLock(folder):
                return _check("instance_lock", "fail", "a second agent got the lock")
        except AlreadyRunningError:
            pass
    with InstanceLock(folder):                    # released: the next agent may start
        pass
    return _check("instance_lock", "pass", "one agent per folder; the lock is released on exit")


def check_real_state() -> Check:
    # Existence only: the file is not opened, and its path (which holds the user name) is not recorded.
    exists = (default_state_dir() / CREDENTIAL_FILE).exists()
    return _check("existing_pairing", "info", "whether this computer already holds an agent credential",
                  credential_present=exists)


def run(smi_path: Optional[Path] = None) -> dict[str, Any]:
    windows = sys.platform.startswith("win")
    smi_path = smi_path or nvidia_smi_path()
    checks: list[Check] = [check_python(), check_hardware(windows), check_live_reading(), *check_gpu(smi_path)]
    with tempfile.TemporaryDirectory(prefix="northflint-8a-") as tmp:
        scratch = Path(tmp)
        checks += [*check_failure_handling(scratch), check_credential_store(scratch, windows),
                   check_instance_lock(scratch)]
    checks.append(check_real_state())
    counts: dict[str, int] = {}
    for check in checks:
        counts[check["status"]] = counts.get(check["status"], 0) + 1
    return {"report_version": REPORT_VERSION, "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "source": "observed on this computer" if windows else "not a Windows PC: physical checks pending",
            "platform": {"system": platform.system(), "release": platform.release(), "version": platform.version(),
                         "machine": platform.machine()},
            "summary": counts, "checks": checks}


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.windows_validation", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, help="also write the JSON report to this file")
    args = parser.parse_args(argv)
    report = run()
    text = json.dumps(report, indent=2)
    print(text)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    failed = [check["id"] for check in report["checks"] if check["status"] == "fail"]
    print(f"\n{len(failed)} failed{': ' + ', '.join(failed) if failed else ''}; summary {report['summary']}",
          file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
