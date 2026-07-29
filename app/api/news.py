"""Endpoints actualites et communiques."""

from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Query
from sqlalchemy import text

from app.api.schemas import NewsInterpretationOut, NewsOut
from app.core.database import db_session
from app.services.news_interpretation import explain

router = APIRouter(prefix="/api/v1/news", tags=["news"])

SELECT_SQL = """
    SELECT n.id, c.ticker, c.name, n.title, n.summary, n.source_url,
           n.published_at, n.topics, n.sentiment_label, n.sentiment_score
    FROM news n LEFT JOIN companies c ON c.id = n.company_id
"""


def _to_out(r) -> NewsOut:
    topics = list(r[7]) if r[7] else []
    is_comm = "communiques" in topics
    e = explain(r[3], r[4], is_comm)
    return NewsOut(
        id=r[0], ticker=r[1], company_name=r[2], title=r[3],
        summary=r[4], url=r[5], published_at=r[6],
        feed=topics[0] if topics else None,
        is_communique=is_comm,
        interpretation=NewsInterpretationOut(**e),
        sentiment_label=r[8],
        sentiment_score=float(r[9]) if r[9] is not None else None,
        is_enriched=r[8] is not None,
    )


@router.get("", response_model=list[NewsOut])
async def list_news(
    days: int = Query(14, ge=1, le=180),
    only_companies: bool = False,
    limit: int = Query(40, ge=1, le=200),
):
    """Actualites recentes, toutes sources confondues."""
    clauses = ["n.published_at >= :since"]
    if only_companies:
        clauses.append("n.company_id IS NOT NULL")

    async with db_session() as session:
        rows = (
            await session.execute(
                text(f"""
                    {SELECT_SQL}
                    WHERE {' AND '.join(clauses)}
                    ORDER BY n.published_at DESC
                    LIMIT :lim
                """),
                {"since": date.today() - timedelta(days=days), "lim": limit},
            )
        ).all()
    return [_to_out(r) for r in rows]


@router.get("/by-ticker", response_model=dict[str, list[NewsOut]])
async def news_by_ticker(days: int = Query(30, ge=1, le=365)):
    """Actualites groupees par titre — pour enrichir les signaux d'un coup."""
    async with db_session() as session:
        rows = (
            await session.execute(
                text(f"""
                    {SELECT_SQL}
                    WHERE n.company_id IS NOT NULL
                      AND n.published_at >= :since
                    ORDER BY n.published_at DESC
                """),
                {"since": date.today() - timedelta(days=days)},
            )
        ).all()

    grouped: dict[str, list[NewsOut]] = {}
    for r in rows:
        grouped.setdefault(r[1], []).append(_to_out(r))
    return grouped


@router.get("/{ticker}", response_model=list[NewsOut])
async def news_for_ticker(ticker: str, limit: int = Query(20, ge=1, le=100)):
    """Historique des actualites d'un titre."""
    async with db_session() as session:
        rows = (
            await session.execute(
                text(f"""
                    {SELECT_SQL}
                    WHERE c.ticker = :t
                    ORDER BY n.published_at DESC
                    LIMIT :lim
                """),
                {"t": ticker.upper(), "lim": limit},
            )
        ).all()
    return [_to_out(r) for r in rows]