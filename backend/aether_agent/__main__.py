"""Command line for the NORTHFLINT agent. Nothing runs until you start it:

    python -m aether_agent pair      pair this computer (needs the owner's pairing code and approval)
    python -m aether_agent run       send heartbeats in the foreground until Ctrl-C
    python -m aether_agent status    show the local pairing state (no secrets)
    python -m aether_agent forget    delete this computer's local credential
    python -m aether_agent probe     show what the agent reads on this computer (no server needed)

Options (before the command): --server http://127.0.0.1:8000, --state-dir PATH,
--interval SECONDS (15-300, default 30). The agent never installs itself,
starts at login or keeps running after it is stopped.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
from pathlib import Path
from typing import Any, Optional, Sequence

from .collector import hardware_report, live_reading
from .config import DEFAULT_INTERVAL_S, DEFAULT_SERVER, AgentConfig, ConfigError, default_state_dir
from .identity import IdentityError, IdentityStore, describe
from .lifecycle import GOODBYE_TIMEOUT_S, Agent, AgentError
from .tls import TlsConfigError
from .transport import Response


def _stop_on_signals(stop: threading.Event) -> None:
    def handle(signum: int, frame: Any) -> None:
        stop.set()
    # SIGBREAK is Ctrl+Break in a Windows console; it does not exist elsewhere.
    for sig in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGBREAK", None)):
        if sig is not None:
            signal.signal(sig, handle)


def _probe() -> int:
    """Prints the hardware report and one live reading, exactly as a heartbeat
    would carry them. Reads only; sends nothing anywhere."""
    reading = live_reading()
    print(json.dumps({
        "hardware": hardware_report(),
        "live": {"cpu_utilization_percent": reading.cpu_utilization_percent,
                 "memory_utilization_percent": reading.memory_utilization_percent,
                 "uptime_s": reading.uptime_s},
        "gpus": [gpu.as_report() for gpu in reading.gpus],
        "capabilities": reading.capabilities(),
    }, indent=2))
    if not reading.gpus:
        print("No NVIDIA GPU readings (no NVIDIA driver found, or it reported nothing).", file=sys.stderr)
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m aether_agent", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--server", default=DEFAULT_SERVER)
    parser.add_argument("--state-dir", type=Path, default=None)
    parser.add_argument("--interval", type=int, default=DEFAULT_INTERVAL_S)
    parser.add_argument("--tls-ca-file", type=Path, default=None,
                        help="CA certificate of an https server (required for https)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("pair", help="pair this computer with the server")
    commands.add_parser("run", help="send heartbeats until Ctrl-C")
    commands.add_parser("status", help="show the local pairing state")
    commands.add_parser("forget", help="delete the local credential")
    commands.add_parser("probe", help="show what the agent reads on this computer; contacts no server")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.command == "probe":
        return _probe()

    try:
        config = AgentConfig(server_url=args.server, state_dir=args.state_dir or default_state_dir(),
                             interval_s=args.interval, tls_ca_file=args.tls_ca_file)
        agent = Agent(config)
        store = IdentityStore(config.state_dir)
        if args.command == "status":
            try:
                print(describe(store.load()))
            except IdentityError as exc:
                print(exc)
            return 0
        if args.command == "forget":
            removed = store.forget()
            print("Local credential deleted. Revoke the device on the Devices page too." if removed
                  else "There was no local credential.")
            return 0

        finished = threading.Event()
        if os.name == "nt":
            from .windows import SlicedStopEvent, stop_on_console_close
            stop: threading.Event = SlicedStopEvent()
            stop_on_console_close(stop, finished, grace_s=GOODBYE_TIMEOUT_S + 1)
        else:
            stop = threading.Event()
        _stop_on_signals(stop)
        if args.command == "pair":
            print("Create a pairing code on the dashboard's Devices page (signed in as the owner).")
            code = input("Pairing code: ")
            claimed = agent.claim(code)
            print(f"\nConfirmation code: {claimed.confirmation_code}\n"
                  "Enter it on the Devices page to approve this computer. Waiting for approval "
                  "(Ctrl-C to stop waiting; approval stays possible until the code expires)...")
            result = agent.wait_for_approval(stop)
            messages = {"approved": "Approved. Start reporting with: python -m aether_agent run",
                        "rejected": "The pairing was rejected or expired. Run 'forget', then pair again.",
                        "timeout": "No approval yet. Approve it on the Devices page, then run: "
                                   "python -m aether_agent run",
                        "stopped": "Stopped waiting. If you approve it later, run: python -m aether_agent run"}
            print(messages[result])
            return 0 if result == "approved" else 1

        def on_beat(reply: Response) -> None:
            if reply.status == 200:
                logging.info("heartbeat accepted (status: %s)", reply.body.get("status"))

        print(f"NORTHFLINT agent {describe(store.load()) if store.exists() else ''}; Ctrl-C to stop.")
        try:
            outcome = agent.run(stop, on_beat=on_beat)
        finally:
            finished.set()          # lets a Windows console-close handler return
        print({"stopped": "Stopped.", "revoked": "This device was revoked or is unknown to the server. "
                                                  "Run 'forget', then pair again if wanted.",
               "rejected": "The server refused the agent's messages; see the log above.",
               "not_paired": "This computer is not paired. Run: python -m aether_agent pair"}[outcome])
        return 0 if outcome == "stopped" else 1
    except (ConfigError, TlsConfigError, AgentError, IdentityError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
