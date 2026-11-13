"""Versioned API routes. Every v1 endpoint is mounted under /api/v1."""

from fastapi import APIRouter

from . import benchmarks, health, system, telemetry

api_v1 = APIRouter(prefix="/api/v1")
api_v1.include_router(health.router)
api_v1.include_router(system.router)
api_v1.include_router(benchmarks.router)
api_v1.include_router(telemetry.router)
