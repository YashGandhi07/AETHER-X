"""Pairing, the heartbeat loop and clean shutdown.

* One agent per state folder: an exclusive lock (released by the OS even if
  the process dies) refuses a second concurrent loop.
* Pairing refuses to run if this computer already holds a credential, so one
  computer cannot register twice by accident ("forget" first).
* Every wait is ``stop.wait(...)``: a stop request (Ctrl-C) ends any wait at
  once, and the loop sends one short "goodbye" before returning.
* Failures back off exponentially (2 s doubling, capped at max_backoff_s,
  with jitter) and honour Retry-After. Unrecoverable answers stop the loop:
  a revoked or unknown credential (401) or a message the server calls
  malformed (422), which retrying could not fix.
* Message sequence numbers start from the current time in milliseconds and
  increase by one per message, so they keep increasing across restarts.
"""

from __future__ import annotations

import logging
import os
import random
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Any, Callable, Literal, Optional

from . import __version__
from .collector import LiveReading, hardware_report, live_reading
from .config import AgentConfig
from .identity import Identity, IdentityError, IdentityStore
from .tls import ca_fingerprint, client_context
from .transport import Response, Transport, TransportError

logger = logging.getLogger("aether.agent")

LOCK_FILE = "agent.lock"
APPROVAL_POLL_S = 5.0
APPROVAL_TIMEOUT_S = 11 * 60           # the server's approval window is 10 minutes
GOODBYE_TIMEOUT_S = 3.0

RunOutcome = Literal["stopped", "revoked", "rejected", "not_paired"]


class AgentError(Exception):
    """A user-facing failure (message is safe to show)."""


class AlreadyRunningError(AgentError):
    pass


class InstanceLock:
    """Exclusive, non-blocking lock on <state_dir>/agent.lock."""

    def __init__(self, state_dir: Path) -> None:
        self.path = state_dir / LOCK_FILE
        self._handle: Optional[IO[bytes]] = None

    def __enter__(self) -> "InstanceLock":
        handle = open(self.path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)                  # msvcrt locks from the current position; always byte 0
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            raise AlreadyRunningError("Another NORTHFLINT agent is already running for this folder.") from None
        self._handle = handle
        return self

    def __exit__(self, *exc: Any) -> None:
        if self._handle is not None:
            if os.name == "nt":                 # Windows asks for an explicit unlock before closing
                import msvcrt
                self._handle.seek(0)
                msvcrt.locking(self._handle.fileno(), msvcrt.LK_UNLCK, 1)
            self._handle.close()                # on POSIX, closing releases the lock
            self._handle = None


@dataclass(frozen=True)
class Claimed:
    device_id: str
    confirmation_code: str
    approval_expires_at_utc: str


class Backoff:
    def __init__(self, maximum_s: float, rng: Callable[[], float] = random.random) -> None:
        self.maximum_s = maximum_s
        self.failures = 0
        self._rng = rng

    def next_delay(self, retry_after_s: Optional[float] = None) -> float:
        self.failures += 1
        delay = min(self.maximum_s, 2.0 * 2 ** (self.failures - 1))
        delay *= 0.8 + 0.4 * self._rng()                           # +/-20 % jitter
        if retry_after_s is not None:
            delay = max(delay, min(retry_after_s, self.maximum_s))
        return min(delay, self.maximum_s)

    def reset(self) -> None:
        self.failures = 0


class Agent:
    def __init__(self, config: AgentConfig, *, store: Optional[IdentityStore] = None,
                 transport: Optional[Transport] = None,
                 hardware: Callable[[], dict[str, Any]] = hardware_report,
                 live: Callable[[], LiveReading] = live_reading,
                 clock: Callable[[], float] = time.time,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self.config = config
        self.store = store or IdentityStore(config.state_dir)
        ca_file = config.tls_ca_file
        self._ca_sha256 = ca_fingerprint(ca_file) if ca_file else None
        self.transport = transport or Transport(config.server_url, config.timeout_s,
                                                client_context(ca_file) if ca_file else None)
        self._hardware = hardware
        self._live = live
        self._now = now
        self._seq = int(clock() * 1000)
        self._seq_lock = threading.Lock()
        self.heartbeats_sent = 0

    # ---------- pairing ----------

    def claim(self, pairing_code: str) -> Claimed:
        """Exchanges the owner's pairing code for a (pending) credential and saves it."""
        self.store.ensure_dir()
        if self.store.exists():
            raise AgentError("This computer already has an NORTHFLINT identity. Run 'forget' first "
                             "(and revoke the old device on the Devices page).")
        code = "".join(pairing_code.split()).upper()
        if not 12 <= len(code.replace("-", "")) <= 32:
            raise AgentError("That does not look like a pairing code (XXXX-XXXX-XXXX).")
        try:
            reply = self.transport.post("/devices/pair/claim", {"pairing_code": code})
        except TransportError as exc:
            raise AgentError(f"Could not reach the server at {self.config.server_url}: {exc}") from None
        if reply.status == 429:
            raise AgentError("Too many wrong pairing codes; wait a few minutes and try again.")
        if reply.status != 201:
            raise AgentError("The server did not accept that pairing code (wrong, used or expired).")
        try:
            identity = Identity(device_id=uuid.UUID(reply.body["device_id"]),
                                server_url=self.config.server_url, state="pending", claimed_at=self._now(),
                                credential=str(reply.body["credential"]), server_ca_sha256=self._ca_sha256)
            claimed = Claimed(str(identity.device_id), str(reply.body["confirmation_code"]),
                              str(reply.body["approval_expires_at_utc"]))
        except (KeyError, ValueError, TypeError):
            raise AgentError("The server's answer to the pairing request was not understood.") from None
        self.store.save(identity)
        return claimed

    def wait_for_approval(self, stop: threading.Event, timeout_s: float = APPROVAL_TIMEOUT_S,
                          poll_s: float = APPROVAL_POLL_S) -> Literal["approved", "rejected", "timeout", "stopped"]:
        """Polls with a light authenticated request until the owner approves."""
        identity = self.store.load()
        self._check_server(identity)
        if identity.state == "paired":
            return "approved"
        deadline = time.monotonic() + timeout_s
        while not stop.is_set() and time.monotonic() < deadline:
            try:
                reply = self._heartbeat(identity)
            except TransportError:
                reply = None
            if reply is not None and reply.status == 200:
                self.store.save(identity.with_state("paired"))
                return "approved"
            if reply is not None and reply.status == 401:
                return "rejected"                    # rejected, expired or revoked: the credential is dead
            stop.wait(poll_s)
        return "stopped" if stop.is_set() else "timeout"

    # ---------- heartbeats ----------

    def run(self, stop: threading.Event, on_beat: Optional[Callable[[Response], None]] = None) -> RunOutcome:
        """The heartbeat loop. Returns when ``stop`` is set or the server refuses the device for good."""
        self.store.ensure_dir()
        with InstanceLock(self.config.state_dir):
            try:
                identity = self.store.load()
            except IdentityError:
                return "not_paired"
            self._check_server(identity)
            backoff = Backoff(self.config.max_backoff_s)
            outcome: RunOutcome = "stopped"
            try:
                while not stop.is_set():
                    delay, final = self._beat_once(identity, backoff, on_beat)
                    if final is not None:
                        outcome = final
                        break
                    stop.wait(delay)
            finally:
                if outcome == "stopped":
                    self._goodbye(identity)
            return outcome

    def _beat_once(self, identity: Identity, backoff: Backoff,
                   on_beat: Optional[Callable[[Response], None]]) -> tuple[float, Optional[RunOutcome]]:
        try:
            reply = self._heartbeat(identity)
        except TransportError as exc:
            delay = backoff.next_delay()
            logger.warning("heartbeat failed (%s); retrying in %.0f s", exc, delay)
            return delay, None
        if on_beat is not None:
            on_beat(reply)
        if reply.status == 200:
            backoff.reset()
            self.heartbeats_sent += 1
            if identity.state == "pending":           # approved while we were not watching
                self.store.save(identity.with_state("paired"))
            return float(self.config.interval_s), None
        code = reply.error_code
        if reply.status == 401:
            logger.error("the server no longer accepts this device (revoked or unknown); stopping")
            return 0.0, "revoked"
        if reply.status == 403 and code == "device_not_approved":
            return float(self.config.interval_s), None
        if reply.status == 409 and code == "message_replayed":
            with self._seq_lock:                       # our clock went backwards: jump ahead
                self._seq = max(self._seq, int(time.time() * 1000)) + 1000
            return backoff.next_delay(), None
        if reply.status == 422:
            logger.error("the server refused the heartbeat as malformed (%s); stopping", code)
            return 0.0, "rejected"
        delay = backoff.next_delay(reply.retry_after_s)
        logger.warning("heartbeat refused (HTTP %s, %s); retrying in %.0f s", reply.status, code, delay)
        return delay, None

    def _check_server(self, identity: Identity) -> None:
        """The credential is only ever sent to the server that issued it (exact
        scheme, host spelling and port), whatever the command line says."""
        if identity.server_url != self.config.server_url:
            raise AgentError(f"This identity belongs to {identity.server_url}, not {self.config.server_url}; "
                             "refusing to send its credential elsewhere.")
        if identity.server_ca_sha256 != self._ca_sha256:
            raise AgentError("The CA certificate given with --tls-ca-file is not the one this computer was "
                             "paired with; refusing to send the credential.")

    def _next_seq(self) -> int:
        with self._seq_lock:
            self._seq += 1
            return self._seq

    def _heartbeat(self, identity: Identity) -> Response:
        reading = self._live()
        body: dict[str, Any] = {
            "seq": self._next_seq(), "sent_at_utc": self._now().isoformat(),
            "agent_version": __version__, "interval_s": self.config.interval_s,
            "monitoring": "active", "hardware": self._hardware(), "capabilities": reading.capabilities(),
        }
        for key in ("cpu_utilization_percent", "memory_utilization_percent", "uptime_s"):
            value = getattr(reading, key)
            if value is not None:
                body[key] = round(float(value), 3)
        if reading.gpus:
            body["gpus"] = [gpu.as_report() for gpu in reading.gpus]
        return self.transport.post("/devices/self/heartbeat", body, identity.credential)

    def _goodbye(self, identity: Identity) -> None:
        """One short attempt; shutdown never waits on an unreachable server."""
        try:
            self.transport.post("/devices/self/goodbye",
                                {"seq": self._next_seq(), "sent_at_utc": self._now().isoformat()},
                                identity.credential, timeout_s=GOODBYE_TIMEOUT_S)
        except TransportError:
            logger.info("could not tell the server that the agent stopped (it will show as stale, then offline)")
