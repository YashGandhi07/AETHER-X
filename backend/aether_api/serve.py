"""Starts the API with a validated listener.

    python -m aether_api.serve                                   # 127.0.0.1:8000
    python -m aether_api.serve --port 8443 --tls-cert server.crt --tls-key server.key
    python -m aether_api.serve --host 192.168.1.20 --tls-cert … --tls-key … --check

``--check`` validates the listener and its certificate and exits without
listening. Only loopback listeners can be started (see ``listener.py``).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Optional, Sequence

from .listener import ListenerError, check_listener, require_startable, uvicorn_options


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m aether_api.serve", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--tls-cert", type=Path)
    parser.add_argument("--tls-key", type=Path)
    parser.add_argument("--check", action="store_true", help="validate only; do not listen")
    args = parser.parse_args(argv)
    try:
        listener = check_listener(args.host, args.port, args.tls_cert, args.tls_key)
        if args.check:
            scheme = "https" if listener.tls else "http"
            expiry = f", certificate valid until {listener.cert_expires:%Y-%m-%d}" if listener.cert_expires else ""
            print(f"OK: {scheme}://{listener.host}:{listener.port}{expiry}")
            require_startable(listener)
            return 0
        require_startable(listener)
    except ListenerError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    import uvicorn
    uvicorn.run("aether_api.main:app", **uvicorn_options(listener))
    return 0


if __name__ == "__main__":
    sys.exit(main())
