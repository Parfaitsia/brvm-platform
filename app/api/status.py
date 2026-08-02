"""Endpoint d'etat du systeme (complementaire a /health)."""

from __future__ import annotations

from datetime import date, datetime

from fastapi import APIRouter
from sqlalchemy import text

from app.api.schemas import HealthOut
from app.core.database import db_session
from app.ml.strategy import CONFIG

router = APIRouter(prefix="/api/v1", tags=["status"])


@router.get("/status", response_model=HealthOut)
async def system_status():
    """Etat des donnees : fraicheur, volumetrie, derniers signaux."""
    async with db_session() as session:
        last_price = (
            await session.execute(text("SELECT MAX(trade_date) FROM prices"))
        ).scalar()
        total = (await session.execute(text("SELECT COUNT(*) FROM prices"))).scalar()
        companies = (
            await session.execute(
                text("SELECT COUNT(*) FROM companies WHERE is_active IS TRUE")
            )
        ).scalar()
        last_signal = (
            await session.execute(text("SELECT MAX(as_of_date) FROM signals"))
        ).scalar()

    lag = (date.today() - last_price).days if last_price else None
    status = "ok" if (lag is not None and lag <= 4) else "stale"

    return HealthOut(
        status=status,
        strategy_threshold=CONFIG["threshold_up"],
        strategy_horizon_days=CONFIG["horizon_days"],
        last_trade_date=last_price,
        days_since_last_price=lag,
        total_prices=total or 0,
        companies=companies or 0,
        last_signal_date=last_signal,
        checked_at=datetime.now(),
    )