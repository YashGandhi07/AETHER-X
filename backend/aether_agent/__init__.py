"""NORTHFLINT desktop agent: pairs this computer with an NORTHFLINT server (with
the owner's explicit approval) and reports authenticated heartbeats with
genuine hardware facts and live CPU and memory load.

It runs only when started by hand, in the foreground, and stops completely on
Ctrl-C. It installs nothing, starts nothing at login and runs no commands it
receives. Components:

    config     validated settings (server must be on this machine for now)
    identity   the device credential on disk (0600 file in a 0700 folder)
    transport  bounded HTTP to the server (no redirects, no proxies, size limits)
    collector  hardware facts and live load read from this computer
    lifecycle  pairing, the heartbeat loop, backoff, single-instance lock, stop
"""

__version__ = "0.1.0"
