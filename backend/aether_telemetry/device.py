"""A stable, privacy-preserving identifier for this machine.

The raw hardware identifier (IOPlatformUUID on macOS, /etc/machine-id on
Linux) is never returned, stored or logged. It is hashed with an
application-specific key, the approach systemd recommends for machine ids:
the result is stable for this machine but cannot be reversed or correlated
with identifiers other software derives from the same source.
"""

from __future__ import annotations

import functools
import hashlib
import hmac
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

# Changing this key changes every device id; the version suffix allows that deliberately.
# It predates the NORTHFLINT rename and is kept so device ids stay the same.
_APP_KEY = b"aether-x/device-id/v1"
_IOREG = "/usr/sbin/ioreg"
_IOREG_TIMEOUT_S = 5.0
_PLATFORM_UUID = re.compile(r'"IOPlatformUUID"\s*=\s*"([0-9A-Fa-f-]{36})"')
_MACHINE_ID_PATHS = (Path("/etc/machine-id"), Path("/var/lib/dbus/machine-id"))


@dataclass(frozen=True)
class DeviceId:
    value: Optional[str]           # 32 hex characters, or None when no source exists
    error: Optional[str] = None    # why it is unavailable


def derive_device_id(raw_identifier: str) -> str:
    """App-specific pseudonym for a raw machine identifier (HMAC-SHA256, 128 bits)."""
    normalized = raw_identifier.strip().lower().encode()
    return hmac.new(_APP_KEY, normalized, hashlib.sha256).hexdigest()[:32]


@functools.cache
def device_id() -> DeviceId:
    """This machine's id. Cached: the source does not change while the process runs."""
    try:
        raw = _raw_identifier()
    except (OSError, subprocess.SubprocessError) as exc:
        return DeviceId(None, f"machine identifier could not be read ({type(exc).__name__})")
    if raw is None:
        return DeviceId(None, f"no machine identifier source on {sys.platform}")
    return DeviceId(derive_device_id(raw))


def _raw_identifier() -> Optional[str]:
    if sys.platform == "darwin":
        # Fixed argv, no shell, minimal environment: same rules as aether_bench.
        output = subprocess.run(
            [_IOREG, "-rd1", "-c", "IOPlatformExpertDevice"], capture_output=True, text=True,
            timeout=_IOREG_TIMEOUT_S, check=True, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
            stdin=subprocess.DEVNULL).stdout
        match = _PLATFORM_UUID.search(output)
        return match.group(1) if match else None
    for path in _MACHINE_ID_PATHS:
        if path.is_file() and (text := path.read_text().strip()):
            return text
    return None
