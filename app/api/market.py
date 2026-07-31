"""Endpoints marche : entreprises, cotations, series de prix, indicateurs."""

from __future__ import annotations

from datetime import date

import pandas as pd
from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import text

from app.api.schemas import (
    CompanyOut,
    FeatureSnapshotOut,
    MarketSummaryOut,
    PriceOut,
    PriceSeriesOut,
    QuoteOut,
)
from app.core.database import db_session

router = APIRouter(prefix="/api/v1/market", tags=["market"])


@router.get("/companies", response_model=list[CompanyOut])
async def list_companies(active_only: bool = True):
    """Liste des societes cotees suivies."""
    sql = "SELECT ticker, name, country, sector, is_active FROM companies"
    if active_only:
        sql += " WHERE is_active IS TRUE"
    sql += " ORDER BY ticker"
    async with db_session() as session:
        rows = (await session.execute(text(sql))).all()
    return [
        CompanyOut(ticker=r[0], name=r[1], country=r[2], sector=r[3], is_active=r[4])
        for r in rows
    ]


@router.get("/quotes", response_model=list[QuoteOut])
async def latest_quotes():
    """Cotations de la derniere seance, avec variation."""
    async with db_session() as session:
        rows = (
            await session.execute(
                text("""
                    WITH last AS (SELECT MAX(trade_date) AS d FROM prices),
                    ranked AS (
                        SELECT p.company_id, p.trade_date, p.close_price, p.volume,
                               LAG(p.close_price) OVER (
                                   PARTITION BY p.company_id ORDER BY p.trade_date
                               ) AS prev
                        FROM prices p
                        WHERE p.trade_date <= (SELECT d FROM last)
                    )
                    SELECT c.ticker, c.name, r.trade_date, r.close_price,
                           r.prev, r.volume, c.sector
                    FROM ranked r
                    JOIN companies c ON c.id = r.company_id
                    WHERE r.trade_date = (SELECT d FROM last)
                      AND c.is_active IS TRUE
                    ORDER BY c.ticker
                """)
            )
        ).all()

    out = []
    for ticker, name, d, close, prev, vol, sector in rows:
        change = (float(close) / float(prev) - 1) * 100 if prev else None
        out.append(QuoteOut(
            ticker=ticker, name=name, sector=sector, trade_date=d, close=close,
            previous_close=prev,
            change_pct=round(change, 2) if change is not None else None,
            volume=int(vol or 0),
            value_xof=float(close) * float(vol or 0),
        ))
    return out


@router.get("/summary", response_model=MarketSummaryOut)
async def market_summary(top_n: int = Query(5, ge=1, le=20)):
    """Vue d'ensemble de la derniere seance."""
    quotes = await latest_quotes()
    if not quotes:
        raise HTTPException(404, "Aucune cotation disponible")

    with_change = [q for q in quotes if q.change_pct is not None]
    advancers = sum(1 for q in with_change if q.change_pct > 0)
    decliners = sum(1 for q in with_change if q.change_pct < 0)
    unchanged = sum(1 for q in with_change if q.change_pct == 0)
    avg = (
        sum(q.change_pct for q in with_change) / len(with_change)
        if with_change else 0.0
    )

    by_change = sorted(with_change, key=lambda q: q.change_pct, reverse=True)
    by_value = sorted(quotes, key=lambda q: q.value_xof or 0, reverse=True)

    return MarketSummaryOut(
        trade_date=quotes[0].trade_date,
        tickers_count=len(quotes),
        advancers=advancers,
        decliners=decliners,
        unchanged=unchanged,
        avg_change_pct=round(avg, 3),
        total_value_xof=sum(q.value_xof or 0 for q in quotes),
        top_gainers=by_change[:top_n],
        top_losers=by_change[-top_n:][::-1],
        most_active=by_value[:top_n],
    )


@router.get("/prices/{ticker}", response_model=PriceSeriesOut)
async def price_series(
    ticker: str,
    start: date | None = None,
    end: date | None = None,
    limit: int = Query(250, ge=1, le=5000),
):
    """Historique OHLCV d'un titre (les plus recents en premier si pas de bornes)."""
    ticker = ticker.upper()
    clauses = ["c.ticker = :t"]
    params: dict = {"t": ticker, "lim": limit}
    if start:
        clauses.append("p.trade_date >= :start")
        params["start"] = start
    if end:
        clauses.append("p.trade_date <= :end")
        params["end"] = end

    async with db_session() as session:
        rows = (
            await session.execute(
                text(f"""
                    SELECT p.trade_date, p.open_price, p.high_price,
                           p.low_price, p.close_price, p.volume
                    FROM prices p JOIN companies c ON c.id = p.company_id
                    WHERE {' AND '.join(clauses)}
                    ORDER BY p.trade_date DESC
                    LIMIT :lim
                """),
                params,
            )
        ).all()

    if not rows:
        raise HTTPException(404, f"Aucun prix pour {ticker}")

    prices = [
        PriceOut(trade_date=r[0], open=r[1], high=r[2], low=r[3],
                 close=r[4], volume=int(r[5] or 0))
        for r in reversed(rows)  # ordre chronologique en sortie
    ]
    return PriceSeriesOut(
        ticker=ticker,
        count=len(prices),
        start_date=prices[0].trade_date,
        end_date=prices[-1].trade_date,
        prices=prices,
    )


@router.get("/features/{ticker}", response_model=FeatureSnapshotOut)
async def feature_snapshot(ticker: str):
    """Indicateurs techniques calcules a la derniere seance.

    Les features sont recalculees a la volee depuis l'historique complet
    (memes fonctions causales que le pipeline ML).
    """
    from app.ml.features.matrix import build_feature_matrix

    ticker = ticker.upper()
    async with db_session() as session:
        rows = (
            await session.execute(
                text("""
                    SELECT p.trade_date, p.open_price, p.high_price,
                           p.low_price, p.close_price, p.volume
                    FROM prices p JOIN companies c ON c.id = p.company_id
                    WHERE c.ticker = :t
                    ORDER BY p.trade_date
                """),
                {"t": ticker},
            )
        ).all()

    if len(rows) < 20:
        raise HTTPException(
            404, f"Historique insuffisant pour {ticker} ({len(rows)} seances)"
        )

    df = pd.DataFrame(
        rows, columns=["trade_date", "open", "high", "low", "close", "volume"]
    )
    for col in ("open", "high", "low", "close"):
        df[col] = df[col].astype(float)
    df["volume"] = df["volume"].fillna(0).astype(float)

    feats = build_feature_matrix(df, with_garch=False)
    last = feats.iloc[-1]

    def val(name: str) -> float | None:
        v = last.get(name)
        return float(v) if v is not None and pd.notna(v) else None

    return FeatureSnapshotOut(
        ticker=ticker,
        trade_date=last["trade_date"],
        close=float(last["close"]),
        rsi_14=val("rsi_14"),
        macd=val("macd"),
        macd_signal=val("macd_signal"),
        sma_20=val("sma_20"),
        sma_50=val("sma_50"),
        sma_200=val("sma_200"),
        atr_14=val("atr_14"),
        bb_percent_b=val("bb_percent_b"),
        hist_vol_20=val("hist_vol_20"),
        momentum_20=val("momentum_20"),
        regime_trend=(
            str(last["regime_trend"]) if pd.notna(last.get("regime_trend")) else None
        ),
        regime_vol=(
            str(last["regime_vol"]) if pd.notna(last.get("regime_vol")) else None
        ),
    )