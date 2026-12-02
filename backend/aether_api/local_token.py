"""The local operator token: how a command-line client proves it runs as the owner.

Loopback alone does not identify the owner. Any process on this computer can
reach 127.0.0.1, including processes of other user accounts. So a write from
a non-browser client (running a benchmark, recording or resuming telemetry)
must present this token in the ``X-AETHER-Local-Token`` header. The token is
read from a file only the owner can read (0600, in a folder other users
cannot write to), so presenting it means having the owner's file access.

Reads stay open to loopback clients. The emergency stop needs no token
(``access.TOKEN_EXEMPT``), because stopping must never depend on
credentials. Browsers use the owner session and CSRF token instead.

The server creates the file when it starts, if missing, and refuses to start
if the file or its folder is unsafe. The token never appears in logs or
responses.
"""

from __future__ import annotations

import hmac
import os
import secrets
import stat
from pathlib import Path
from typing import Optional

HEADER = "X-AETHER-Local-Token"
_MIN_LENGTH = 32


class LocalTokenError(RuntimeError):
    """The token file is missing, unsafe or unreadable (message is safe to show)."""


def load_or_create(path: Path) -> str:
    path = path.expanduser()
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not os.path.lexists(path):
            _create(path)
        _check_safe(path)
        token = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise LocalTokenError(f"Cannot use the local token file {path}: {exc}") from None
    if len(token) < _MIN_LENGTH:
        raise LocalTokenError(f"{path} does not hold a valid token; delete it and restart to create one.")
    return token


def matches(expected: Optional[str], presented: Optional[str]) -> bool:
    if not expected or not presented:
        return False
    return hmac.compare_digest(expected.encode(), presented.encode())


def _create(path: Path) -> None:
    # Written in full under a temporary name, then linked into place: a
    # concurrent reader never sees a partial token, and if another process
    # created the file first, its token is kept.
    temp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            handle.write(secrets.token_urlsafe(32) + "\n")
        try:
            os.link(temp, path)
        except FileExistsError:
            pass
    finally:
        temp.unlink(missing_ok=True)


def _check_safe(path: Path) -> None:
    if path.is_symlink() or not path.is_file():
        raise LocalTokenError(f"{path} must be a regular file, not a link.")
    if os.name != "posix":
        return                       # Windows: the per-user profile folder's ACL protects it
    for item, forbidden, what in ((path, 0o077, "readable by other users"),
                                  (path.parent, 0o022, "writable by other users")):
        info = item.stat()
        if info.st_uid != os.getuid():
            raise LocalTokenError(f"{item} belongs to another user.")
        if stat.S_IMODE(info.st_mode) & forbidden:
            raise LocalTokenError(f"{item} is {what}; run 'chmod {'600' if item == path else '700'}' on it.")
