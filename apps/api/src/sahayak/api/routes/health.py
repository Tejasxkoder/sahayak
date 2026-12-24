from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from sahayak import __version__

router = APIRouter(tags=["health"])
logger = logging.getLogger("sahayak.health")


@router.get("/healthz", summary="Is the process up?")
async def healthz() -> dict[str, str]:
    """Liveness. Answers without touching the database, so a slow database never gets the
    process restarted."""
    return {"status": "ok", "version": __version__}


@router.get("/readyz", summary="Can it serve traffic?", response_model=None)
async def readyz(request: Request) -> JSONResponse | dict[str, str]:
    """Readiness. Fails with 503 when the database cannot be reached."""
    try:
        async with request.app.state.sessionmaker() as session:
            await session.execute(text("SELECT 1"))
    except Exception:
        logger.warning("readiness check failed", exc_info=True)
        return JSONResponse({"status": "unavailable", "database": "down"}, status_code=503)
    return {"status": "ready", "database": "up"}
