"""GET /api/v1/telemetry/current: a live CPU and memory reading (localhost only)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from ..models import ErrorResponse, TelemetryResponse
from ..telemetry import TelemetryService
from .access import require_local_access

router = APIRouter(prefix="/telemetry", tags=["telemetry"])


def get_telemetry_service(request: Request) -> TelemetryService:
    return request.app.state.telemetry_service  # type: ignore[no-any-return]


# A sync handler: FastAPI runs it in a worker thread, so the CPU sampling
# window blocks that thread, never the event loop.
@router.get(
    "/current",
    response_model=TelemetryResponse,
    summary="Live CPU and memory readings of this machine (localhost only)",
    description="Blocks for the CPU sampling window (0.5 s). Metrics that cannot be read "
                "are returned with value null, available false and an error reason.",
    dependencies=[Depends(require_local_access)],
    responses={403: {"model": ErrorResponse}, 503: {"model": ErrorResponse}},
)
def current_telemetry(
        service: Annotated[TelemetryService, Depends(get_telemetry_service)]) -> TelemetryResponse:
    return service.current()
