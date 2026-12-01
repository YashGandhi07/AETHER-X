"""The device's identity on disk: its id and bearer credential.

Stored like an SSH private key: one JSON file, mode 0600, in a folder of mode
0700 owned by the current user, outside any Git repository (so it cannot be
committed by accident). It is written atomically and read only if those
permissions still hold. The credential is never printed or logged; this
module's objects hide it from ``repr``.

There is no default credential: a device has one only after the owner
approved its pairing. ``forget`` deletes it locally (revoke it on the server
too, from the Devices page).

Why a file and not the macOS Keychain: the same code then works on Windows
and Linux, and the threat it defends against (other users, accidental
commits, backups of the repository) is covered by the permissions. A
platform keychain is a reasonable later step.
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional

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

    def with_state(self, state: Literal["pending", "paired"]) -> "Identity":
        return Identity(self.device_id, self.server_url, state, self.claimed_at, self.credential)


class IdentityStore:
    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self.path = state_dir / CREDENTIAL_FILE

    # ---------- folder ----------

    def ensure_dir(self) -> None:
        """Creates the folder (0700) or checks an existing one."""
        _refuse_inside_git_repo(self.state_dir)
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = self.state_dir.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise IdentityError(f"{self.state_dir} must be a real folder, not a link.")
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
            identity = Identity(device_id=uuid.UUID(data["device_id"]), server_url=str(data["server_url"]),
                                state=data["state"], claimed_at=datetime.fromisoformat(data["claimed_at"]),
                                credential=str(data["credential"]))
        except (OSError, ValueError, KeyError, TypeError):
            raise IdentityError(f"{self.path} is unreadable or damaged; forget and pair again.") from None
        if identity.state not in ("pending", "paired") or not identity.credential.startswith(CREDENTIAL_PREFIX):
            raise IdentityError(f"{self.path} is damaged; forget and pair again.")
        return identity

    def save(self, identity: Identity) -> None:
        """Atomic: a crash leaves the old file or the new one, never half of one."""
        self.ensure_dir()
        payload = json.dumps({
            "device_id": str(identity.device_id), "server_url": identity.server_url, "state": identity.state,
            "claimed_at": identity.claimed_at.astimezone(timezone.utc).isoformat(),
            "credential": identity.credential,
        }).encode("utf-8")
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

    def forget(self) -> bool:
        """Deletes the local credential. Returns whether there was one."""
        if not self.exists():
            return False
        self.path.unlink()
        return True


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
