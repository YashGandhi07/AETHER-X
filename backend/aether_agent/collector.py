"""What the agent reports about this computer: hardware facts (read once at
start) and live load (read for each heartbeat).

Only genuine readings: a value that cannot be read is omitted, never guessed.
GPUs come only from the NVIDIA driver's own read-only query (``gpu.py``);
without one, no GPU is claimed. No hardware identifier
(serial number, platform UUID, MAC address) is read or sent; the server knows
this device only by the random id it issued at pairing.

macOS has been run for real. The Windows branch is tested on GitHub's
Windows runners but not yet on a physical PC (Section 8A procedure:
docs/validation/WINDOWS_8A.md). The Linux branch has not been run.
"""

from __future__ import annotations

import platform
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

import psutil

from aether_telemetry import DeviceId, TelemetrySnapshot, collect

from .gpu import GpuReading, read_nvidia_gpus

_SYSCTL = "/usr/sbin/sysctl"
_SUBPROCESS_TIMEOUT_S = 2.0
LIVE_CPU_SAMPLE_S = 0.5                 # the same light window the API uses
_PRINTABLE_MAX = {"os_version": 64, "cpu_model": 128}


def os_family(platform_name: str = sys.platform) -> Optional[str]:
    if platform_name == "darwin":
        return "macos"
    if platform_name.startswith("win"):
        return "windows"
    if platform_name.startswith("linux"):
        return "linux"
    return None


def _clean(value: Optional[str], limit: int) -> Optional[str]:
    """Printable, trimmed and bounded, or None."""
    if not value:
        return None
    value = "".join(ch for ch in value.strip() if ch.isprintable())
    return value[:limit] or None


def _cpu_model(family: str) -> Optional[str]:
    try:
        if family == "macos":
            out = subprocess.run([_SYSCTL, "-n", "machdep.cpu.brand_string"], capture_output=True, text=True,
                                 timeout=_SUBPROCESS_TIMEOUT_S, check=True, stdin=subprocess.DEVNULL,
                                 env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
            return out.stdout.strip()
        if family == "linux":
            for line in Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="replace").splitlines():
                if line.lower().startswith("model name"):
                    return line.split(":", 1)[1].strip()
            return None
        if family == "windows":
            return _windows_cpu_name()
        return platform.processor() or None
    except (OSError, ImportError, subprocess.SubprocessError, ValueError):
        return None


def _windows_cpu_name() -> Optional[str]:
    """The marketing name Windows shows in Task Manager (platform.processor()
    only gives "Intel64 Family 6 Model ..."). Read-only registry access."""
    import winreg
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
        value, _ = winreg.QueryValueEx(key, "ProcessorNameString")
    return str(value) if value else None


def _os_version(family: str) -> Optional[str]:
    if family == "macos":
        version = platform.mac_ver()[0]
        return f"macOS {version}" if version else None
    if family == "windows":
        return f"Windows {platform.release()} ({platform.version()})"
    try:
        info = platform.freedesktop_os_release()
        return info.get("PRETTY_NAME") or info.get("NAME")
    except OSError:
        return f"Linux {platform.release()}"


def _count(read: Callable[[], Optional[int]]) -> Optional[int]:
    try:
        value = read()
    except (OSError, psutil.Error, RuntimeError):
        return None
    return value if isinstance(value, int) and value > 0 else None


def hardware_report(platform_name: str = sys.platform) -> dict[str, Any]:
    """Static facts about this computer. Raises RuntimeError on an unsupported OS."""
    family = os_family(platform_name)
    if family is None:
        raise RuntimeError(f"unsupported operating system: {platform_name}")
    report: dict[str, Any] = {
        "os_family": family,
        "os_version": _clean(_os_version(family), _PRINTABLE_MAX["os_version"]) or family,
        "architecture": "".join(ch for ch in platform.machine() if ch.isalnum() or ch in "_.-")[:32] or "unknown",
        "cpu_model": _clean(_cpu_model(family), _PRINTABLE_MAX["cpu_model"]),
        "cpu_logical_count": _count(lambda: psutil.cpu_count(logical=True)),
        "cpu_physical_count": _count(lambda: psutil.cpu_count(logical=False)),
        "memory_total_bytes": _count(lambda: psutil.virtual_memory().total),
    }
    return {key: value for key, value in report.items() if value is not None}


@dataclass(frozen=True)
class LiveReading:
    cpu_utilization_percent: Optional[float]
    memory_utilization_percent: Optional[float]
    uptime_s: Optional[float]
    gpus: tuple[GpuReading, ...] = ()

    def capabilities(self) -> list[str]:
        """Only what was actually measured this time."""
        measured = [("telemetry.cpu", self.cpu_utilization_percent),
                    ("telemetry.memory", self.memory_utilization_percent),
                    ("telemetry.uptime", self.uptime_s),
                    ("telemetry.gpu", self.gpus or None)]
        return ["heartbeat", *[name for name, value in measured if value is not None]]


def _no_hardware_id() -> DeviceId:
    return DeviceId(None, "not read by the agent")


def live_reading(read: Callable[..., TelemetrySnapshot] = collect,
                 read_gpus: Callable[[], list[GpuReading]] = read_nvidia_gpus) -> LiveReading:
    """One reading of current load (blocks for the 0.5 s CPU window)."""
    snapshot = read(LIVE_CPU_SAMPLE_S, device=_no_hardware_id)
    return LiveReading(cpu_utilization_percent=snapshot.cpu_utilization.value,
                       memory_utilization_percent=snapshot.memory_utilization.value,
                       uptime_s=snapshot.uptime.value,
                       gpus=tuple(read_gpus()))
