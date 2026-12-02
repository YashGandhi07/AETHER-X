"""Application entry point.

    uvicorn aether_api.main:app --app-dir backend --host 127.0.0.1 --port 8000

``create_app`` builds a fully configured instance; tests call it with their
own settings and metadata provider.
"""

from __future__ import annotations

import asyncio
import logging
import re
import signal
import threading
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from . import __version__, local_token
from .actions import ActionService
from .auth import AuthService
from .benchmarks import BenchmarkService
from .body_limit import BodySizeLimit
from .config import Settings
from .database import Database
from .devices import DeviceService
from .errors import register_exception_handlers
from .forwarding import RefuseForwardingHeaders
from .logging_config import configure_logging
from .network import NetworkPolicy
from .persistence import BenchmarkStore
from .routes import api_v1
from .system_info import SystemInfoProvider
from .telemetry import TelemetryService
from .telemetry_store import TelemetryStore
from .telemetry_stream import TelemetryBroadcaster

access_log = logging.getLogger("aether.api.access")
logger = logging.getLogger("aether.api")

# Accept a caller's request id only if it is short and plain, so it cannot
# inject content into logs or headers; otherwise generate one.
_SAFE_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")


_EXIT_SIGNALS = (signal.SIGINT, signal.SIGTERM)


def _end_streams_on_exit_signal(broadcaster: TelemetryBroadcaster) -> Callable[[], None]:
    """Ends open telemetry streams as soon as the server is asked to stop.

    uvicorn waits for open connections to finish before it runs the lifespan
    shutdown, and an SSE stream never finishes on its own, so without this a
    Ctrl+C would hang until clients left. The server's own handlers (already
    installed when the lifespan starts) still run afterwards. Returns a
    function that restores them. Does nothing off the main thread (tests).
    """
    if threading.current_thread() is not threading.main_thread():
        return lambda: None
    loop = asyncio.get_running_loop()
    previous: dict[int, Any] = {}

    def handle(signum: int, frame: Any) -> None:
        loop.call_soon_threadsafe(broadcaster.stop_accepting)
        handler = previous.get(signum)
        if callable(handler):
            handler(signum, frame)

    for sig in _EXIT_SIGNALS:
        previous[sig] = signal.signal(sig, handle)

    def restore() -> None:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    return restore


def create_app(settings: Optional[Settings] = None,
               system_info_provider: Optional[SystemInfoProvider] = None,
               benchmark_service: Optional[BenchmarkService] = None,
               database: Optional[Database] = None,
               benchmark_store: Optional[BenchmarkStore] = None,
               telemetry_service: Optional[TelemetryService] = None,
               telemetry_store: Optional[TelemetryStore] = None,
               telemetry_broadcaster: Optional[TelemetryBroadcaster] = None,
               auth_service: Optional[AuthService] = None,
               device_service: Optional[DeviceService] = None,
               action_service: Optional[ActionService] = None) -> FastAPI:
    settings = settings or Settings.from_environment()
    configure_logging(settings.log_level)
    # Lazy: no connection is opened until a caller needs one.
    database = database or Database.from_environment()
    store = benchmark_store or BenchmarkStore(database)

    telemetry = telemetry_service or TelemetryService(stale_after_s=settings.telemetry_stale_after_s)
    broadcaster = telemetry_broadcaster or TelemetryBroadcaster(
        telemetry, interval_s=settings.telemetry_interval_s,
        max_subscribers=settings.telemetry_stream_max_clients)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if settings.local_token_file:      # fail closed: an unsafe token file stops startup
            app.state.local_token = local_token.load_or_create(Path(settings.local_token_file))
            logger.info("command-line writes need the token in %s", settings.local_token_file)
        restore_signals = _end_streams_on_exit_signal(broadcaster)
        try:
            yield
        finally:
            restore_signals()
        await broadcaster.close()  # end open streams and stop the shared sampler
        telemetry.close()    # interrupt recordings and retries in progress
        database.dispose()   # close pooled connections

    app = FastAPI(title="NORTHFLINT API", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.system_info_provider = (
        system_info_provider or SystemInfoProvider.from_engine(settings.engine_timeout_s))
    app.state.benchmark_service = (
        benchmark_service or BenchmarkService.from_engine(settings.benchmark_timeout_s, store))
    app.state.database = database
    app.state.benchmark_store = store
    app.state.telemetry_service = telemetry
    app.state.telemetry_store = telemetry_store or TelemetryStore(database)
    app.state.telemetry_broadcaster = broadcaster
    app.state.auth_service = auth_service or AuthService(database, settings)
    app.state.device_service = device_service or DeviceService(database)
    app.state.action_service = action_service or ActionService(database)

    # Only the explicitly listed origins (validated in Settings; '*' is
    # rejected) may read responses or send the owner's session cookie. Writes
    # from a browser also need the X-CSRF-Token header (see routes/access.py).
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_credentials=True,
        allow_methods=["GET", "POST"],
        allow_headers=["X-Request-ID", "X-CSRF-Token", "Content-Type", "Idempotency-Key"],
        expose_headers=["X-Request-ID"],
        max_age=600,
    )

    @app.middleware("http")
    async def request_context(request: Request,
                              call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        incoming = request.headers.get("x-request-id", "")
        request_id = incoming if _SAFE_REQUEST_ID.fullmatch(incoming) else uuid.uuid4().hex
        request.state.request_id = request_id
        started = time.perf_counter()
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        if request.url.scheme == "https":
            # Browsers then refuse plain HTTP to this host for a year.
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        # Path only: query strings may carry data that does not belong in logs.
        access_log.info("request", extra={"fields": {
            "request_id": request_id, "method": request.method, "path": request.url.path,
            "status": response.status_code,
            "duration_ms": round((time.perf_counter() - started) * 1000, 3)}})
        return response

    register_exception_handlers(app)
    app.include_router(api_v1)
    app.add_middleware(BodySizeLimit)
    app.add_middleware(RefuseForwardingHeaders)
    # Outermost: nothing is served to another computer unless the policy allows it.
    app.add_middleware(NetworkPolicy)
    return app


app = create_app()
