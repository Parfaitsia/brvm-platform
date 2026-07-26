"""Endpoints explications de mouvements."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import text

from app.api.schemas import ExplanationOut
from app.core.database import db_session

router = APIRouter(prefix="/api/v1/explanations", tags=["explanations"])


def _to_out(r) -> ExplanationOut:
    return ExplanationOut(
        ticker=r[0], trade_date=r[1], return_pct=float(r[2]),
        movement_type=r[3], confidence_level=r[4], explanation_fr=r[5],
        market_move_pct=float(r[6]) if r[6] is not None else None,
        sector_move_pct=float(r[7]) if r[7] is not None else None,
        volume=int(r[8]) if r[8] is not None else None,
    )


SELECT_SQL = """
    SELECT c.ticker, e.trade_date, e.return_pct, e.movement_type,
           e.confidence_level, e.explanation_fr, e.market_move_pct,
           e.sector_move_pct, e.volume
    FROM price_movement_explanations e
    JOIN companies c ON c.id = e.company_id
"""


@router.get("", response_model=list[ExplanationOut])
async def list_explanations(
    trade_date: date | None = None,
    confidence: str | None = Query(None, pattern="^(HIGH|MEDIUM|LOW|UNKNOWN)$"),
    min_abs_return: float = Query(0.0, ge=0.0, le=1.0),
    limit: int = Query(50, ge=1, le=200),
):
    """Explications d'une seance (par defaut la plus recente)."""
    clauses = ["ABS(e.return_pct) >= :minr"]
    params: dict = {"minr": min_abs_return, "lim": limit}

    if trade_date:
        clauses.append("e.trade_date = :d")
        params["d"] = trade_date
    else:
        clauses.append(
            "e.trade_date = (SELECT MAX(trade_date) FROM price_movement_explanations)"
        )
    if confidence:
        clauses.append("e.confidence_level = :conf")
        params["conf"] = confidence

    async with db_session() as session:
        rows = (
            await session.execute(
                text(f"""
                    {SELECT_SQL}
                    WHERE {' AND '.join(clauses)}
                    ORDER BY ABS(e.return_pct) DESC
                    LIMIT :lim
                """),
                params,
            )
        ).all()
    return [_to_out(r) for r in rows]


@router.get("/{ticker}", response_model=list[ExplanationOut])
async def explanations_for_ticker(ticker: str, limit: int = Query(30, ge=1, le=200)):
    """Historique des explications d'un titre."""
    async with db_session() as session:
        rows = (
            await session.execute(
                text(f"""
                    {SELECT_SQL}
                    WHERE c.ticker = :t
                    ORDER BY e.trade_date DESC
                    LIMIT :lim
                """),
                {"t": ticker.upper(), "lim": limit},
            )
        ).all()

    if not rows:
        raise HTTPException(404, f"Aucune explication pour {ticker.upper()}")
    return [_to_out(r) for r in rows]
