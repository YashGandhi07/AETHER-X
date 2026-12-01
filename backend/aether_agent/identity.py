"""The device's identity on disk: its id and bearer credential.

Stored like an SSH private key: one JSON file, mode 0600, in a folder of mode
0700 owned by the current user, outside any Git repository (so it cannot be
committed by accident). It is written atomically and read only if those
permissions still hold. The credential is never printed or logged; this
module's objects hide it from ``repr``.

There is no default credential: a device has one only after the owner
approved its pairing. ``forget`` deletes it locally (revoke it on the server
too, from the Devices page).

On Windows, permission bits mean nothing, so the credential is additionally
encrypted with DPAPI for the current Windows user (see ``windows.py``); the
file then holds ``credential_protected`` instead of ``credential``. The folder
is under %LOCALAPPDATA%, which Windows already limits to that user, SYSTEM
and administrators.

Why a file and not the macOS Keychain: the same code then works on every
platform, and the threat it defends against (other users, accidental
commits, backups of the repository) is covered by the permissions. A
platform keychain is a reasonable later step.
"""

from __future__ import annotations

import base64
import json
import os
import stat
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional, Protocol

CREDENTIAL_FILE = "credential.json"
CREDENTIAL_PREFIX = "aetherdev_"


class IdentityError(Exception):
    """The stored identity is missing, unsafe or unreadable (message is safe to show)."""


@dataclass(frozen=True)
class Identity:
    device_id: uuid.UUID
    server_url: str
    state: Literal["pending", "paired"]
    claimed_at: datetime
    credential: str = field(repr=False)
    # SHA-256 of the CA that vouched for an https server at pairing; None for http.
    server_ca_sha256: Optional[str] = None

    def with_state(self, state: Literal["pending", "paired"]) -> "Identity":
        return Identity(self.device_id, self.server_url, state, self.claimed_at, self.credential,
                        self.server_ca_sha256)


class Sealer(Protocol):
    """Encrypts the credential at rest. ``unseal`` raises ValueError if it cannot."""

    scheme: str

    def seal(self, data: bytes) -> bytes: ...

    def unseal(self, data: bytes) -> bytes: ...


_PLATFORM_DEFAULT: Any = object()


def default_sealer() -> Optional[Sealer]:
    if os.name == "nt":
        from .windows import DpapiSealer
        return DpapiSealer()
    return None


class IdentityStore:
    def __init__(self, state_dir: Path, sealer: Optional[Sealer] = _PLATFORM_DEFAULT) -> None:
        """``sealer`` defaults to DPAPI on Windows and none elsewhere; ``None``
        means the plain format protected only by file permissions."""
        self.state_dir = state_dir
        self.path = state_dir / CREDENTIAL_FILE
        self.sealer = default_sealer() if sealer is _PLATFORM_DEFAULT else sealer

    # ---------- folder ----------

    def ensure_dir(self) -> None:
        """Creates the folder (0700) or checks an existing one."""
        _refuse_inside_git_repo(self.state_dir)
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = self.state_dir.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise IdentityError(f"{self.state_dir} must be a real folder, not a link.")
        if self.state_dir.is_junction():              # Windows' other kind of link
            raise IdentityError(f"{self.state_dir} must be a real folder, not a junction.")
        if _owner_mismatch(info):
            raise IdentityError(f"{self.state_dir} belongs to another user.")
        if os.name == "posix" and info.st_mode & 0o077:
            os.chmod(self.state_dir, 0o700)           # tighten a folder we own

    # ---------- credential ----------

    def exists(self) -> bool:
        return self.path.exists() or self.path.is_symlink()

    def load(self) -> Identity:
        if not self.exists():
            raise IdentityError("This computer is not paired. Run: python -m aether_agent pair")
        info = self.path.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise IdentityError(f"{self.path} must be a regular file, not a link.")
        if _owner_mismatch(info):
            raise IdentityError(f"{self.path} belongs to another user; refusing to use it.")
        if os.name == "posix" and info.st_mode & 0o077:
            raise IdentityError(f"{self.path} is readable by other users (mode {oct(info.st_mode & 0o777)}). "
                                "Run 'chmod 600' on it, or forget and pair again.")
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            credential = self._read_credential(data)
            identity = Identity(device_id=uuid.UUID(data["device_id"]), server_url=str(data["server_url"]),
                                state=data["state"], claimed_at=datetime.fromisoformat(data["claimed_at"]),
                                credential=credential, server_ca_sha256=data.get("server_ca_sha256"))
        except IdentityError:
            raise
        except (OSError, ValueError, KeyError, TypeError):
            raise IdentityError(f"{self.path} is unreadable or damaged; forget and pair again.") from None
        fingerprint = identity.server_ca_sha256
        if identity.state not in ("pending", "paired") or not identity.credential.startswith(CREDENTIAL_PREFIX) \
                or (fingerprint is not None and not _is_sha256_hex(fingerprint)):
            raise IdentityError(f"{self.path} is damaged; forget and pair again.")
        return identity

    def save(self, identity: Identity) -> None:
        """Atomic: a crash leaves the old file or the new one, never half of one."""
        self.ensure_dir()
        record: dict[str, object] = {
            "device_id": str(identity.device_id), "server_url": identity.server_url, "state": identity.state,
            "claimed_at": identity.claimed_at.astimezone(timezone.utc).isoformat(),
        }
        if identity.server_ca_sha256 is not None:
            record["server_ca_sha256"] = identity.server_ca_sha256
        if self.sealer is None:
            record["credential"] = identity.credential
        else:
            sealed = self.sealer.seal(identity.credential.encode("utf-8"))
            record["credential_protected"] = {"scheme": self.sealer.scheme,
                                              "data": base64.b64encode(sealed).decode("ascii")}
        payload = json.dumps(record).encode("utf-8")
        fd, temp = tempfile.mkstemp(prefix=".credential-", dir=self.state_dir)
        try:
            if hasattr(os, "fchmod"):      # mkstemp already uses 0600; make it explicit
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, self.path)
        except BaseException:
            try:
                os.unlink(temp)
            except OSError:
                pass
            raise

    def _read_credential(self, data: dict) -> str:
        """Plain on POSIX, sealed on Windows; a file in the other format is refused
        rather than guessed at (a plain credential on Windows was never protected)."""
        if self.sealer is None:
            if "credential_protected" in data:
                raise IdentityError(f"{self.path} was encrypted on Windows and cannot be used here; "
                                    "forget and pair again.")
            return str(data["credential"])
        protected = data.get("credential_protected")
        if "credential" in data or not isinstance(protected, dict) or protected.get("scheme") != self.sealer.scheme:
            raise IdentityError(f"{self.path} is not encrypted for this Windows user; forget and pair again.")
        try:
            return self.sealer.unseal(base64.b64decode(protected["data"], validate=True)).decode("utf-8")
        except (ValueError, KeyError, TypeError):
            raise IdentityError(f"{self.path} cannot be decrypted by this Windows user "
                                "(it was created by another user or on another computer); "
                                "forget and pair again.") from None

    def forget(self) -> bool:
        """Deletes the local credential. Returns whether there was one."""
        if not self.exists():
            return False
        self.path.unlink()
        return True


def _is_sha256_hex(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)


def _owner_mismatch(info: os.stat_result) -> bool:
    return hasattr(os, "getuid") and info.st_uid != os.getuid()


def _refuse_inside_git_repo(path: Path) -> None:
    for parent in [path.resolve(), *path.resolve().parents]:
        if (parent / ".git").exists():
            raise IdentityError(f"{path} is inside a Git repository ({parent}); keep credentials outside it.")


def describe(identity: Optional[Identity]) -> str:
    """Safe one-line summary (no credential)."""
    if identity is None:
        return "not paired"
    return f"{identity.state} device {identity.device_id} on {identity.server_url}"
