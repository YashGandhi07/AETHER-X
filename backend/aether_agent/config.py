"""Agent settings, validated up front. Bounds keep the agent light: one
heartbeat every 15-300 s (default 30), requests time out, and backoff after
failures is capped.

The server must be on this machine (loopback) for now. HTTPS works there
already and always needs ``tls_ca_file`` (see ``tls.py``); allowing other
hosts is a separate, later step that will require HTTPS.
"""

from __future__ import annotations

import ipaddress
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional
from urllib.parse import urlsplit

DEFAULT_SERVER = "http://127.0.0.1:8000"
MIN_INTERVAL_S, MAX_INTERVAL_S, DEFAULT_INTERVAL_S = 15, 300, 30
DEFAULT_TIMEOUT_S = 10.0
MAX_BACKOFF_S = 300.0


class ConfigError(ValueError):
    """A setting is invalid (message is safe to show)."""


def default_state_dir(environ: Mapping[str, str] = os.environ, platform: str = sys.platform) -> Path:
    """Per-user folder outside any repository. macOS is tested; the others are
    the platforms' conventional locations, not yet tested. The folder names
    predate the NORTHFLINT rename and are kept so existing credentials are found."""
    home = Path(environ.get("HOME") or Path.home())
    if platform == "darwin":
        return home / "Library" / "Application Support" / "AETHER X Agent"
    if platform.startswith("win"):
        return Path(environ.get("LOCALAPPDATA") or home / "AppData" / "Local") / "AETHER X Agent"
    return Path(environ.get("XDG_STATE_HOME") or home / ".local" / "state") / "aether-x-agent"


def validate_server_url(url: str) -> str:
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError("The server address must look like http://127.0.0.1:8000.")
    if parts.username or parts.password or parts.query or parts.fragment or parts.path not in ("", "/"):
        raise ConfigError("The server address must be just scheme://host[:port].")
    host = parts.hostname
    loopback = host == "localhost"
    if not loopback:
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
    if not loopback:
        raise ConfigError("For now the agent only talks to a server on this computer "
                          "(127.0.0.1, ::1 or localhost).")
    return f"{parts.scheme}://{parts.netloc}"


@dataclass(frozen=True)
class AgentConfig:
    server_url: str = DEFAULT_SERVER
    state_dir: Path = field(default_factory=default_state_dir)
    interval_s: int = DEFAULT_INTERVAL_S
    timeout_s: float = DEFAULT_TIMEOUT_S
    max_backoff_s: float = MAX_BACKOFF_S
    tls_ca_file: Optional[Path] = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "server_url", validate_server_url(self.server_url))
        https = self.server_url.startswith("https://")
        if https and self.tls_ca_file is None:
            raise ConfigError("An https server needs --tls-ca-file: the CA certificate that signed its certificate.")
        if not https and self.tls_ca_file is not None:
            raise ConfigError("--tls-ca-file is only used with an https server address.")
        if not MIN_INTERVAL_S <= self.interval_s <= MAX_INTERVAL_S:
            raise ConfigError(f"The heartbeat interval must be {MIN_INTERVAL_S}-{MAX_INTERVAL_S} s.")
        if not 1 <= self.timeout_s <= 30:
            raise ConfigError("The request timeout must be 1-30 s.")
        if not 1 <= self.max_backoff_s <= 3600:
            raise ConfigError("The maximum backoff must be 1-3600 s.")
