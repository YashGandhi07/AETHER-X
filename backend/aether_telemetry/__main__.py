"""Command line: print one live telemetry snapshot.

    backend/.venv/bin/python -m aether_telemetry              # readable table
    backend/.venv/bin/python -m aether_telemetry --json       # full snapshot
    backend/.venv/bin/python -m aether_telemetry --cpu-sample 1.0
"""

from __future__ import annotations

import argparse
import json
import sys

from .collector import DEFAULT_CPU_SAMPLE_S, MAX_CPU_SAMPLE_S, MIN_CPU_SAMPLE_S, Metric, collect

_GIB = 1024 ** 3


def _describe(metric: Metric, scale: float = 1.0, unit: str | None = None, digits: int = 1) -> str:
    if metric.value is None:
        return f"unavailable ({metric.error})"
    text = f"{metric.value / scale:,.{digits}f}"
    suffix = metric.unit if unit is None else unit
    return f"{text} {suffix}" if suffix else text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m aether_telemetry",
                                     description="Print one live CPU and memory snapshot.")
    parser.add_argument("--json", action="store_true", help="print the full snapshot as JSON")
    parser.add_argument("--cpu-sample", type=float, default=DEFAULT_CPU_SAMPLE_S, metavar="SECONDS",
                        help=f"CPU utilization window, {MIN_CPU_SAMPLE_S}-{MAX_CPU_SAMPLE_S} s "
                             f"(default {DEFAULT_CPU_SAMPLE_S})")
    args = parser.parse_args(argv)
    try:
        snapshot = collect(args.cpu_sample)
    except ValueError as exc:
        parser.error(str(exc))

    if args.json:
        print(json.dumps(snapshot.to_dict(), indent=2))
        return 0
    rows = [
        ("Collected (UTC)", snapshot.collected_at.isoformat(timespec="milliseconds")),
        ("Device id", snapshot.device_id or f"unavailable ({snapshot.device_id_error})"),
        (f"CPU utilization ({snapshot.cpu_sample_s:g} s window)",
         _describe(snapshot.cpu_utilization, unit="%")),
        ("Logical CPUs", _describe(snapshot.cpu_logical_count, unit="", digits=0)),
        ("Memory total", _describe(snapshot.memory_total, _GIB, "GiB", 2)),
        ("Memory available", _describe(snapshot.memory_available, _GIB, "GiB", 2)),
        ("Memory utilization", _describe(snapshot.memory_utilization, unit="%")),
        ("Uptime", _describe(snapshot.uptime, 3600, "h", 2)),
    ]
    width = max(len(label) for label, _ in rows)
    for label, value in rows:
        print(f"{label:<{width}}  {value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
