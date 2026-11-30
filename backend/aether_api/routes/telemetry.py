"""Telemetry routes (localhost only):

    GET  /api/v1/telemetry/current   live reading; never writes to the database
    POST /api/v1/telemetry/samples   take a bounded number of readings and save them
    GET  /api/v1/telemetry/history   saved readings, filtered and paginated
    GET  /api/v1/telemetry/stream    live readings as Server-Sent Events; never writes
    GET  /api/v1/telemetry/stream/status   open streams and sampler state
    POST /api/v1/telemetry/stop      emergency stop: end streams, interrupt recording, refuse sampling
    POST /api/v1/telemetry/resume    lift the emergency stop
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from fastapi.exceptions import RequestValidationError
from pydantic import AwareDatetime

from ..models import (
    DEVICE_ID_PATTERN,
    MAX_TELEMETRY_HISTORY_OFFSET,
    MAX_TELEMETRY_HISTORY_PAGE_SIZE,
    ErrorResponse,
    LiveTelemetryResponse,
    TelemetryHistoryResponse,
    TelemetryRecordRequest,
    TelemetryRecordResponse,
    TelemetryStopResponse,
    TelemetryStreamStatus,
)
from ..telemetry import TelemetryService, format_utc
from ..telemetry_store import TelemetryStore, to_sample_model
from ..telemetry_stream import TelemetryBroadcaster
from .access import require_local_access

router = APIRouter(prefix="/telemetry", tags=["telemetry"],
                   dependencies=[Depends(require_local_access)])


def get_telemetry_service(request: Request) -> TelemetryService:
    return request.app.state.telemetry_service  # type: ignore[no-any-return]


def get_telemetry_store(request: Request) -> TelemetryStore:
    return request.app.state.telemetry_store  # type: ignore[no-any-return]


def get_telemetry_broadcaster(request: Request) -> TelemetryBroadcaster:
    return request.app.state.telemetry_broadcaster  # type: ignore[no-any-return]


# Sync handlers: FastAPI runs them in worker threads, so CPU sampling windows
# and database calls block a thread, never the event loop.
@router.get(
    "/current",
    response_model=LiveTelemetryResponse,
    summary="Live CPU and memory readings of this machine (localhost only)",
    description="Blocks for the CPU sampling window (0.5 s). Metrics that cannot be read "
                "are returned with value null, available false and an error reason. "
                "`freshness` reports the reading's age when sent. Nothing is saved.",
    responses={403: {"model": ErrorResponse}, 503: {"model": ErrorResponse}},
)
def current_telemetry(
        service: Annotated[TelemetryService, Depends(get_telemetry_service)]) -> LiveTelemetryResponse:
    return service.current()


@router.post(
    "/samples",
    status_code=201,
    response_model=TelemetryRecordResponse,
    summary="Take fresh readings and save them (localhost only)",
    description="Takes `count` readings with `interval_s` between them, then saves them "
                "together in one transaction. One recording runs at a time.",
    responses={403: {"model": ErrorResponse}, 422: {"model": ErrorResponse},
               429: {"model": ErrorResponse}, 500: {"model": ErrorResponse},
               503: {"model": ErrorResponse}},
)
def record_telemetry(body: TelemetryRecordRequest,
                     service: Annotated[TelemetryService, Depends(get_telemetry_service)],
                     store: Annotated[TelemetryStore, Depends(get_telemetry_store)],
                     ) -> TelemetryRecordResponse:
    snapshots = service.record(body.count, body.interval_s)
    return TelemetryRecordResponse(items=[to_sample_model(row) for row in store.save(snapshots)])


@router.get(
    "/history",
    response_model=TelemetryHistoryResponse,
    summary="Saved readings, newest first (localhost only)",
    responses={403: {"model": ErrorResponse}, 422: {"model": ErrorResponse},
               500: {"model": ErrorResponse}, 503: {"model": ErrorResponse}},
)
def telemetry_history(
        store: Annotated[TelemetryStore, Depends(get_telemetry_store)],
        device_id: Annotated[Optional[str], Query(pattern=DEVICE_ID_PATTERN)] = None,
        since: Annotated[Optional[AwareDatetime], Query(
            description="inclusive; ISO 8601 with a time zone")] = None,
        until: Annotated[Optional[AwareDatetime], Query(
            description="exclusive; ISO 8601 with a time zone")] = None,
        limit: Annotated[int, Query(ge=1, le=MAX_TELEMETRY_HISTORY_PAGE_SIZE)] = 100,
        offset: Annotated[int, Query(ge=0, le=MAX_TELEMETRY_HISTORY_OFFSET)] = 0,
) -> TelemetryHistoryResponse:
    if since is not None and until is not None and since >= until:
        raise RequestValidationError([{"loc": ("query", "until"), "msg": "until must be after since",
                                       "type": "value_error"}])
    page = store.history(device_id=device_id, since=since, until=until, limit=limit, offset=offset)
    return TelemetryHistoryResponse(
        items=[to_sample_model(row) for row in page.rows], total=page.total, limit=limit,
        offset=offset, device_id=device_id, since_utc=_utc_or_none(since),
        until_utc=_utc_or_none(until))


def _utc_or_none(value: Optional[datetime]) -> Optional[str]:
    return None if value is None else format_utc(value)


# Async on purpose: the stream only awaits queues; sampling happens on the
# broadcaster's worker thread, so an open stream never holds a server thread.
@router.get(
    "/stream",
    response_class=StreamingResponse,
    summary="Live readings as Server-Sent Events (localhost only)",
    description="`text/event-stream`. One `telemetry` event per sampling interval "
                "(`AETHER_TELEMETRY_INTERVAL_S`, default 2 s) with the same body as "
                "`/current`; `telemetry_error` events when a reading fails; `: heartbeat` "
                "comments when idle; a final `end` event when the server ends the stream. "
                "All clients share one sampler. Nothing is saved.",
    responses={200: {"content": {"text/event-stream": {}}},
               403: {"model": ErrorResponse}, 429: {"model": ErrorResponse},
               503: {"model": ErrorResponse}},
)
async def telemetry_stream(
        broadcaster: Annotated[TelemetryBroadcaster, Depends(get_telemetry_broadcaster)],
) -> StreamingResponse:
    broadcaster.check_available()  # refusals are sent before any stream bytes
    return StreamingResponse(
        broadcaster.events(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get(
    "/stream/status",
    response_model=TelemetryStreamStatus,
    summary="Open telemetry streams and shared sampler state (localhost only)",
    responses={403: {"model": ErrorResponse}},
)
async def telemetry_stream_status(
        broadcaster: Annotated[TelemetryBroadcaster, Depends(get_telemetry_broadcaster)],
) -> TelemetryStreamStatus:
    return broadcaster.status()


# Async: both only flip in-memory state and touch the broadcaster, which
# lives on the event loop. Stopping never waits for a reading to finish.
@router.post(
    "/stop",
    response_model=TelemetryStopResponse,
    summary="Emergency stop for telemetry monitoring (localhost only)",
    description="Ends every open stream (`event: end`, reason `emergency_stop`), interrupts a "
                "recording in progress (it saves nothing) and refuses `/current`, `/samples` and "
                "`/stream` with `503 telemetry_stopped` until `POST /telemetry/resume`. "
                "Idempotent. Held in memory: a restarted server starts unstopped.",
    responses={403: {"model": ErrorResponse}},
)
async def stop_telemetry(
        service: Annotated[TelemetryService, Depends(get_telemetry_service)],
        broadcaster: Annotated[TelemetryBroadcaster, Depends(get_telemetry_broadcaster)],
) -> TelemetryStopResponse:
    interrupted = service.stop()
    return TelemetryStopResponse(stopped=True, streams_ended=broadcaster.end_all("emergency_stop"),
                                 recording_interrupted=interrupted)


@router.post(
    "/resume",
    response_model=TelemetryStopResponse,
    summary="Lift the telemetry emergency stop (localhost only)",
    responses={403: {"model": ErrorResponse}},
)
async def resume_telemetry(
        service: Annotated[TelemetryService, Depends(get_telemetry_service)],
) -> TelemetryStopResponse:
    service.resume()
    return TelemetryStopResponse(stopped=False, streams_ended=0, recording_interrupted=False)
