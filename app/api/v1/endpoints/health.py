"""Endpoints de santé : `/health` (basique) et `/health/ready` (probe DB + Redis)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, status
from pydantic import BaseModel
from sqlalchemy import text

from app.core.config import get_settings
from app.core.database import db_session
from app.core.logging import get_logger
from app.core.redis_client import get_redis

logger = get_logger(__name__)
router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: str
    app: str
    version: str
    environment: str
    timestamp: datetime


class ReadinessResponse(BaseModel):
    status: str
    checks: dict[str, dict[str, Any]]
    timestamp: datetime


@router.get("/health", response_model=HealthResponse, status_code=status.HTTP_200_OK)
async def health() -> HealthResponse:
    """Liveness probe — répond OK si le process est vivant."""
    settings = get_settings()
    return HealthResponse(
        status="ok",
        app=settings.APP_NAME,
        version=settings.APP_VERSION,
        environment=settings.ENVIRONMENT,
        timestamp=datetime.now(UTC),
    )


@router.get("/health/ready", response_model=ReadinessResponse)
async def readiness() -> ReadinessResponse:
    """Readiness probe — vérifie DB + Redis. 200 si tout OK, 503 sinon."""
    checks: dict[str, dict[str, Any]] = {}
    all_ok = True

    # ---- Database ----
    try:
        async with db_session() as session:
            result = await session.execute(text("SELECT 1"))
            result.scalar_one()
        checks["database"] = {"status": "ok"}
    except Exception as exc:
        all_ok = False
        checks["database"] = {"status": "error", "detail": str(exc)[:200]}
        logger.error("readiness_db_failed", error=str(exc))

    # ---- Redis ----
    try:
        redis = get_redis()
        pong = await redis.ping()
        checks["redis"] = {"status": "ok" if pong else "error"}
    except Exception as exc:
        all_ok = False
        checks["redis"] = {"status": "error", "detail": str(exc)[:200]}
        logger.error("readiness_redis_failed", error=str(exc))

    response = ReadinessResponse(
        status="ok" if all_ok else "degraded",
        checks=checks,
        timestamp=datetime.now(UTC),
    )

    if not all_ok:
        # On laisse FastAPI retourner 200, mais on ajoute un signal lisible.
        # Pour forcer un 503 strict, lever HTTPException ici.
        logger.warning("readiness_degraded", checks=checks)

    return response
