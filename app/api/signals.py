"""Endpoints signaux et predictions."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import text

from app.api.schemas import PredictionOut, SignalOut
from app.core.database import db_session

router = APIRouter(prefix="/api/v1/signals", tags=["signals"])


async def _fetch_signals(
    as_of: date | None = None,
    action: str | None = None,
    min_probability: float = 0.0,
) -> list[SignalOut]:
    """Logique metier, avec de vrais defauts Python.

    NE PAS appeler directement une fonction d'endpoint depuis une autre :
    ses defauts sont des objets Query() que FastAPI ne resout qu'au moment
    d'une requete HTTP reelle.
    """
    clauses = ["s.probability_up >= :minp"]
    params: dict = {"minp": min_probability}

    if as_of:
        clauses.append("s.as_of_date = :d")
        params["d"] = as_of
    else:
        clauses.append("s.as_of_date = (SELECT MAX(as_of_date) FROM signals)")
    if action:
        clauses.append("s.action = CAST(:act AS signal_action)")
        params["act"] = action

    async with db_session() as session:
        rows = (
            await session.execute(
                text(f"""
                    SELECT c.ticker, c.name, s.as_of_date, s.action,
                           s.horizon_days, s.probability_up, s.entry_price,
                           s.stop_loss, s.position_size_pct, s.rationale,
                           s.model_version
                    FROM signals s JOIN companies c ON c.id = s.company_id
                    WHERE {' AND '.join(clauses)}
                    ORDER BY s.probability_up DESC
                """),
                params,
            )
        ).all()

    return [
        SignalOut(
            ticker=r[0], name=r[1], as_of_date=r[2], action=str(r[3]),
            horizon_days=r[4], probability_up=float(r[5]),
            entry_price=r[6], stop_loss=r[7],
            position_size_pct=float(r[8]) if r[8] is not None else None,
            rationale=r[9], model_version=r[10],
        )
        for r in rows
    ]


@router.get("", response_model=list[SignalOut])
async def list_signals(
    as_of: date | None = None,
    action: str | None = Query(None, pattern="^(BUY|SELL|HOLD)$"),
    min_probability: float = Query(0.0, ge=0.0, le=1.0),
):
    """Signaux d'une seance (par defaut la plus recente)."""
    return await _fetch_signals(as_of, action, min_probability)


@router.get("/buy", response_model=list[SignalOut])
async def buy_signals(as_of: date | None = None):
    """Raccourci : signaux d'achat de la derniere seance."""
    return await _fetch_signals(as_of=as_of, action="BUY")


@router.get("/history/{ticker}", response_model=list[SignalOut])
async def signal_history(ticker: str, limit: int = Query(60, ge=1, le=500)):
    """Historique des signaux d'un titre."""
    async with db_session() as session:
        rows = (
            await session.execute(
                text("""
                    SELECT c.ticker, c.name, s.as_of_date, s.action,
                           s.horizon_days, s.probability_up, s.entry_price,
                           s.stop_loss, s.position_size_pct, s.rationale,
                           s.model_version
                    FROM signals s JOIN companies c ON c.id = s.company_id
                    WHERE c.ticker = :t
                    ORDER BY s.as_of_date DESC
                    LIMIT :lim
                """),
                {"t": ticker.upper(), "lim": limit},
            )
        ).all()

    if not rows:
        raise HTTPException(404, f"Aucun signal pour {ticker.upper()}")

    return [
        SignalOut(
            ticker=r[0], name=r[1], as_of_date=r[2], action=str(r[3]),
            horizon_days=r[4], probability_up=float(r[5]),
            entry_price=r[6], stop_loss=r[7],
            position_size_pct=float(r[8]) if r[8] is not None else None,
            rationale=r[9], model_version=r[10],
        )
        for r in rows
    ]


@router.get("/predictions/{ticker}", response_model=list[PredictionOut])
async def predictions(ticker: str, as_of: date | None = None):
    """Predictions brutes (3 horizons) pour un titre."""
    clauses = ["c.ticker = :t"]
    params: dict = {"t": ticker.upper()}
    if as_of:
        clauses.append("pr.as_of_date = :d")
        params["d"] = as_of
    else:
        clauses.append(
            "pr.as_of_date = (SELECT MAX(as_of_date) FROM predictions)"
        )

    async with db_session() as session:
        rows = (
            await session.execute(
                text(f"""
                    SELECT c.ticker, pr.as_of_date, pr.horizon_days,
                           pr.probability_up, pr.model_name, pr.model_version
                    FROM predictions pr JOIN companies c ON c.id = pr.company_id
                    WHERE {' AND '.join(clauses)}
                    ORDER BY pr.horizon_days
                """),
                params,
            )
        ).all()

    if not rows:
        raise HTTPException(404, f"Aucune prediction pour {ticker.upper()}")

    return [
        PredictionOut(
            ticker=r[0], as_of_date=r[1], horizon_days=r[2],
            probability_up=float(r[3]), model_name=r[4], model_version=r[5],
        )
        for r in rows
    ]