"""Windows-only helpers, written against the Win32 API through ctypes so the
agent needs no extra packages.

* DPAPI (``CryptProtectData``) encrypts the credential with a key derived
  from the signed-in Windows user's logon secret. Another user, or the same
  file copied to another computer, cannot decrypt it. POSIX permission bits
  do nothing on Windows, so this replaces the 0600 check there.
* A console control handler lets the agent say goodbye to the server when
  its console window is closed or the user logs off or shuts down, which
  Python's signal module does not report.
* ``SlicedStopEvent`` keeps Ctrl+C responsive during long waits.

Importing this module on another OS is harmless; calling its functions is not.
"""

from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes
from typing import Any, Optional

# Binds the ciphertext to this application: other software running as the
# same user cannot decrypt it with a plain CryptUnprotectData call. Kept from
# before the NORTHFLINT rename: changing it would make stored credentials unreadable.
_ENTROPY = b"AETHER X agent credential v1"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1

CTRL_CLOSE_EVENT, CTRL_LOGOFF_EVENT, CTRL_SHUTDOWN_EVENT = 2, 5, 6


class DpapiError(Exception):
    """DPAPI refused to encrypt or decrypt (message is safe to show)."""


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> tuple[_Blob, Any]:
    buffer = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), buffer


def _call(name: str, data: bytes) -> bytes:
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)        # type: ignore[attr-defined]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)      # type: ignore[attr-defined]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    data_in, _keep_in = _blob(data)
    entropy, _keep_entropy = _blob(_ENTROPY)
    data_out = _Blob()
    ok = getattr(crypt32, name)(ctypes.byref(data_in), None, ctypes.byref(entropy), None, None,
                                _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(data_out))
    if not ok:
        raise DpapiError(f"Windows could not {'encrypt' if name == 'CryptProtectData' else 'decrypt'} "
                         f"the credential (error {ctypes.get_last_error()}).")  # type: ignore[attr-defined]
    try:
        return ctypes.string_at(data_out.pbData, data_out.cbData)
    finally:
        kernel32.LocalFree(data_out.pbData)


def protect(data: bytes) -> bytes:
    return _call("CryptProtectData", data)


def unprotect(data: bytes) -> bytes:
    return _call("CryptUnprotectData", data)


class DpapiSealer:
    """Credential sealer used by IdentityStore on Windows."""

    scheme = "dpapi-user"

    def seal(self, data: bytes) -> bytes:
        return protect(data)

    def unseal(self, data: bytes) -> bytes:
        try:
            return unprotect(data)
        except DpapiError:
            raise ValueError("not decryptable by this Windows user") from None


class SlicedStopEvent(threading.Event):
    """A stop event whose waits wake at least once a second. On Windows a long
    blocking wait may not be interrupted by Ctrl+C, so the signal handler that
    sets the event would otherwise run only when the heartbeat interval ends."""

    def wait(self, timeout: Optional[float] = None) -> bool:
        deadline = None if timeout is None else time.monotonic() + timeout
        while not self.is_set():
            left = 1.0 if deadline is None else deadline - time.monotonic()
            if left <= 0:
                return False
            super().wait(min(left, 1.0))
        return True


_handler_ref: Any = None    # ctypes callbacks must outlive their registration


def stop_on_console_close(stop: threading.Event, finished: threading.Event, grace_s: float) -> None:
    """On console close, log-off or shutdown: ask the agent to stop and give it
    up to ``grace_s`` to send its goodbye. Windows ends the process once the
    handler returns (or after about 5 s), so the wait has to happen here."""
    global _handler_ref

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)  # type: ignore[attr-defined]
    def handler(ctrl_type: int) -> bool:
        if ctrl_type in (CTRL_CLOSE_EVENT, CTRL_LOGOFF_EVENT, CTRL_SHUTDOWN_EVENT):
            stop.set()
            finished.wait(grace_s)
            return True
        return False                 # Ctrl+C / Ctrl+Break: left to Python's signal handlers

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)      # type: ignore[attr-defined]
    if not kernel32.SetConsoleCtrlHandler(handler, True):
        raise OSError(ctypes.get_last_error(), "SetConsoleCtrlHandler failed")  # type: ignore[attr-defined]
    _handler_ref = handler
