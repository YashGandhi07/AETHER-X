"""Service configuration from environment variables, validated at startup.

    AETHER_CORS_ORIGINS        comma-separated origins allowed to call the API
                               (default: the local Next.js dev server)
    AETHER_ENGINE_TIMEOUT_S    seconds before an engine call is killed (default 10)
    AETHER_LOG_LEVEL           DEBUG, INFO, WARNING or ERROR (default INFO)
    AETHER_ENABLE_BENCHMARKS   1/0: allow POST /api/v1/benchmarks/run from
                               localhost (default 1; never reachable remotely)
    AETHER_BENCHMARK_TIMEOUT_S seconds before a benchmark run is killed (default 60)
    AETHER_TELEMETRY_INTERVAL_S seconds between streamed telemetry readings
                               (default 2, allowed 1-60); readings older than
                               twice this are reported as stale
    AETHER_TELEMETRY_STREAM_MAX_CLIENTS  open telemetry streams allowed at
                               once (default 4, allowed 1-16)
    AETHER_SESSION_IDLE_TIMEOUT_S      owner session ends after this much
                               inactivity (default 7200 = 2 h, allowed 300-86400)
    AETHER_SESSION_MAX_AGE_S   owner session ends this long after sign-in,
                               however active (default 43200 = 12 h, allowed
                               3600-604800)
    AETHER_SESSION_COOKIE_SECURE  1/0: mark the session cookie Secure (HTTPS
                               only). Default 0, because local development is
                               plain http on 127.0.0.1; must be 1 whenever the
                               API is served over HTTPS.
    AETHER_LOCAL_TOKEN_FILE    the local operator token that command-line
                               writes must send (default
                               ~/.aether-x/local-api-token, created at start;
                               empty: refuse every command-line write)

Invalid values fail fast with ConfigurationError instead of starting a
misconfigured service.
"""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass
from typing import Mapping, Optional

# Kept from before the NORTHFLINT rename so existing token files keep working.
DEFAULT_LOCAL_TOKEN_FILE = "~/.aether-x/local-api-token"
DEFAULT_CORS_ORIGINS = ("http://localhost:3000", "http://127.0.0.1:3000")
MIN_TELEMETRY_INTERVAL_S = 1.0
MAX_TELEMETRY_INTERVAL_S = 60.0
MAX_TELEMETRY_STREAM_CLIENTS = 16
_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR"})
# scheme://host[:port] with nothing after it; browsers send origins in exactly this form.
_ORIGIN = re.compile(r"https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?")


class ConfigurationError(ValueError):
    """An environment variable has an invalid value."""


@dataclass(frozen=True)
class Settings:
    cors_origins: tuple[str, ...] = DEFAULT_CORS_ORIGINS
    engine_timeout_s: float = 10.0
    log_level: str = "INFO"
    benchmarks_enabled: bool = True
    # The slowest request the API allows (row_sums_column_major, n = 4096,
    # 20 warm-up + 100 measured runs) took 5.32 s on an Apple M5 (Section 3.2);
    # 60 s leaves >10x headroom for slower machines.
    benchmark_timeout_s: float = 60.0
    # 1 s floor: each reading spends 0.5 s measuring CPU load, so faster
    # sampling would keep the sampler itself busy most of the time.
    telemetry_interval_s: float = 2.0
    # Clients share one sampler, so this bounds sockets and queues, not CPU.
    telemetry_stream_max_clients: int = 4
    session_idle_timeout_s: int = 7200
    session_max_age_s: int = 43200
    session_cookie_secure: bool = False
    # None: no command-line client may write (programmatic Settings, tests).
    # from_environment() uses the default file unless told otherwise.
    local_token_file: Optional[str] = None

    def __post_init__(self) -> None:
        for origin in self.cors_origins:
            if origin == "*":
                raise ConfigurationError("wildcard CORS origin '*' is not allowed; list origins explicitly")
            if not _ORIGIN.fullmatch(origin):
                raise ConfigurationError(f"invalid CORS origin {origin!r}; expected scheme://host[:port]")
        if not (math.isfinite(self.engine_timeout_s) and 0 < self.engine_timeout_s <= 300):
            raise ConfigurationError(f"engine timeout must be in (0, 300] s, got {self.engine_timeout_s}")
        if self.log_level not in _LOG_LEVELS:
            raise ConfigurationError(f"log level must be one of {sorted(_LOG_LEVELS)}, got {self.log_level!r}")
        if not (math.isfinite(self.benchmark_timeout_s) and 0 < self.benchmark_timeout_s <= 600):
            raise ConfigurationError(
                f"benchmark timeout must be in (0, 600] s, got {self.benchmark_timeout_s}")
        if not (math.isfinite(self.telemetry_interval_s)
                and MIN_TELEMETRY_INTERVAL_S <= self.telemetry_interval_s <= MAX_TELEMETRY_INTERVAL_S):
            raise ConfigurationError(
                f"telemetry interval must be in [{MIN_TELEMETRY_INTERVAL_S:g}, "
                f"{MAX_TELEMETRY_INTERVAL_S:g}] s, got {self.telemetry_interval_s}")
        if not 1 <= self.telemetry_stream_max_clients <= MAX_TELEMETRY_STREAM_CLIENTS:
            raise ConfigurationError(
                f"telemetry stream client limit must be in [1, {MAX_TELEMETRY_STREAM_CLIENTS}], "
                f"got {self.telemetry_stream_max_clients}")
        if not 300 <= self.session_idle_timeout_s <= 86400:
            raise ConfigurationError(
                f"session idle timeout must be in [300, 86400] s, got {self.session_idle_timeout_s}")
        if not 3600 <= self.session_max_age_s <= 604800:
            raise ConfigurationError(
                f"session max age must be in [3600, 604800] s, got {self.session_max_age_s}")
        if self.session_idle_timeout_s > self.session_max_age_s:
            raise ConfigurationError("session idle timeout cannot exceed the session max age")

    @property
    def telemetry_stale_after_s(self) -> float:
        # Stale once a whole interval has been missed.
        return 2 * self.telemetry_interval_s

    @classmethod
    def from_environment(cls, environ: Mapping[str, str] = os.environ) -> Settings:
        values: dict[str, object] = {}
        if (origins := environ.get("AETHER_CORS_ORIGINS")) is not None:
            values["cors_origins"] = tuple(o.strip() for o in origins.split(",") if o.strip())
        if (timeout := environ.get("AETHER_ENGINE_TIMEOUT_S")) is not None:
            try:
                values["engine_timeout_s"] = float(timeout)
            except ValueError:
                raise ConfigurationError(f"AETHER_ENGINE_TIMEOUT_S is not a number: {timeout!r}") from None
        if (level := environ.get("AETHER_LOG_LEVEL")) is not None:
            values["log_level"] = level.strip().upper()
        if (enabled := environ.get("AETHER_ENABLE_BENCHMARKS")) is not None:
            flag = enabled.strip().lower()
            if flag not in {"1", "0", "true", "false"}:
                raise ConfigurationError(f"AETHER_ENABLE_BENCHMARKS must be 1/0/true/false, got {enabled!r}")
            values["benchmarks_enabled"] = flag in {"1", "true"}
        if (bench_timeout := environ.get("AETHER_BENCHMARK_TIMEOUT_S")) is not None:
            try:
                values["benchmark_timeout_s"] = float(bench_timeout)
            except ValueError:
                raise ConfigurationError(
                    f"AETHER_BENCHMARK_TIMEOUT_S is not a number: {bench_timeout!r}") from None
        if (interval := environ.get("AETHER_TELEMETRY_INTERVAL_S")) is not None:
            try:
                values["telemetry_interval_s"] = float(interval)
            except ValueError:
                raise ConfigurationError(
                    f"AETHER_TELEMETRY_INTERVAL_S is not a number: {interval!r}") from None
        if (clients := environ.get("AETHER_TELEMETRY_STREAM_MAX_CLIENTS")) is not None:
            try:
                values["telemetry_stream_max_clients"] = int(clients)
            except ValueError:
                raise ConfigurationError(
                    f"AETHER_TELEMETRY_STREAM_MAX_CLIENTS is not an integer: {clients!r}") from None
        for key, attr in (("AETHER_SESSION_IDLE_TIMEOUT_S", "session_idle_timeout_s"),
                          ("AETHER_SESSION_MAX_AGE_S", "session_max_age_s")):
            if (raw := environ.get(key)) is not None:
                try:
                    values[attr] = int(raw)
                except ValueError:
                    raise ConfigurationError(f"{key} is not an integer: {raw!r}") from None
        if (secure := environ.get("AETHER_SESSION_COOKIE_SECURE")) is not None:
            flag = secure.strip().lower()
            if flag not in {"1", "0", "true", "false"}:
                raise ConfigurationError(f"AETHER_SESSION_COOKIE_SECURE must be 1/0/true/false, got {secure!r}")
            values["session_cookie_secure"] = flag in {"1", "true"}
        token_file = environ.get("AETHER_LOCAL_TOKEN_FILE", DEFAULT_LOCAL_TOKEN_FILE).strip()
        values["local_token_file"] = token_file or None
        return cls(**values)  # type: ignore[arg-type]
