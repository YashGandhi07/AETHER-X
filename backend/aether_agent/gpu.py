"""Read-only NVIDIA GPU readings through ``nvidia-smi --query-gpu``.

Only the driver's own nvidia-smi at its standard install locations is run,
never one found on PATH, with a fixed query, a timeout and no shell. The query
only reads; this module never passes any option that changes GPU settings.

A value the driver does not provide ("[N/A]", "[Not Supported]") or that is
out of a plausible range is left out, never estimated. No NVIDIA driver means
an empty list. AMD and Intel GPUs are not detected.
"""

from __future__ import annotations

import csv
import os
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

QUERY_FIELDS = ("name", "memory.total", "memory.free", "utilization.gpu", "temperature.gpu", "power.draw")
TIMEOUT_S = 5.0          # the first query after boot can take a moment while the driver loads
MAX_GPUS = 8
_MIB = 1024 * 1024


@dataclass(frozen=True)
class GpuReading:
    name: str
    memory_total_bytes: Optional[int] = None
    memory_free_bytes: Optional[int] = None
    utilization_percent: Optional[float] = None
    temperature_c: Optional[float] = None
    power_draw_w: Optional[float] = None

    def as_report(self) -> dict[str, Any]:
        fields = {"vendor": "nvidia", **asdict(self)}
        return {key: value for key, value in fields.items() if value is not None}


def nvidia_smi_path(platform: str = sys.platform, environ: Mapping[str, str] = os.environ,
                    is_file: Callable[[Path], bool] = Path.is_file) -> Optional[Path]:
    if platform.startswith("win"):
        system_root = environ.get("SystemRoot") or r"C:\Windows"
        program_files = environ.get("ProgramFiles") or r"C:\Program Files"
        candidates = [Path(system_root) / "System32" / "nvidia-smi.exe",          # current drivers
                      Path(program_files) / "NVIDIA Corporation" / "NVSMI" / "nvidia-smi.exe"]   # older ones
    elif platform.startswith("linux"):
        candidates = [Path("/usr/bin/nvidia-smi")]
    else:
        return None                         # macOS has no NVIDIA driver
    return next((path for path in candidates if is_file(path)), None)


def read_nvidia_gpus(path: Optional[Path] = None, run: Callable[..., Any] = subprocess.run) -> list[GpuReading]:
    path = path or nvidia_smi_path()
    if path is None:
        return []
    windows = sys.platform.startswith("win")
    try:
        result = run([str(path), f"--query-gpu={','.join(QUERY_FIELDS)}", "--format=csv,noheader,nounits"],
                     capture_output=True, text=True, timeout=TIMEOUT_S, check=False, stdin=subprocess.DEVNULL,
                     # Never the console code page, and never an exception: an undecodable byte
                     # would otherwise escape the heartbeat loop and stop the agent.
                     encoding="utf-8", errors="replace",
                     # nvidia-smi needs SystemRoot on Windows to load its DLLs; nothing else is passed on.
                     env={"SystemRoot": os.environ.get("SystemRoot", r"C:\Windows")} if windows
                     else {"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
                     creationflags=subprocess.CREATE_NO_WINDOW if windows else 0)
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []
    return parse_query_output(result.stdout)


def parse_query_output(text: str) -> list[GpuReading]:
    readings = []
    for row in csv.reader(text.splitlines(), skipinitialspace=True):
        if len(row) != len(QUERY_FIELDS):
            continue
        name = "".join(ch for ch in row[0].strip() if ch.isprintable() and ch != "\ufffd").strip()[:128]
        if not name:
            continue
        total_mib, free_mib = _number(row[1], 1, 2 ** 30), _number(row[2], 0, 2 ** 30)
        if total_mib is not None and free_mib is not None and free_mib > total_mib:
            free_mib = None
        readings.append(GpuReading(
            name=name,
            memory_total_bytes=None if total_mib is None else int(total_mib * _MIB),
            memory_free_bytes=None if free_mib is None else int(free_mib * _MIB),
            utilization_percent=_number(row[3], 0, 100),
            temperature_c=_number(row[4], -40, 150),
            power_draw_w=_number(row[5], 0, 2000),
        ))
        if len(readings) == MAX_GPUS:
            break
    return readings


def _number(value: str, low: float, high: float) -> Optional[float]:
    """A finite number within [low, high]; anything else (N/A, Not Supported, garbage) is None."""
    try:
        number = float(value.strip())
    except ValueError:
        return None
    return number if low <= number <= high else None
