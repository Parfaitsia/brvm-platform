"""Endpoints signaux et predictions."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import text

from app.api.schemas import PredictionOut, SignalOut
from app.core.database import db_session

router = APIRouter(prefix="/api/v1/signals", tags=["signals"])

# Les strategies de comparaison ecrivent dans la meme table avec un
# model_version prefixe. Sans filtre, le tableau de bord melangerait les
# convictions du modele et les scores de priorite des alternatives — qui
# n'ont aucun sens probabiliste (une valeur de 0,99 y signifie "premier du
# classement", pas "99 % de chances de hausse").
ALT_PREFIX = "ALT-"


async def _fetch_signals(
    as_of: date | None = None,
    action: str | None = None,
    min_probability: float = 0.0,
    strategy: str | None = None,
) -> list[SignalOut]:
    """Logique metier, avec de vrais defauts Python.

    NE PAS appeler directement une fonction d'endpoint depuis une autre :
    ses defauts sont des objets Query() que FastAPI ne resout qu'au moment
    d'une requete HTTP reelle.
    """
    clauses = ["s.probability_up >= :minp"]
    params: dict = {"minp": min_probability}

    # strategy : None = le modele ML seul (defaut), "all" = tout,
    # sinon le nom d'une strategie de comparaison.
    if strategy is None:
        clauses.append(
            f"(s.model_version IS NULL "
            f"OR s.model_version NOT LIKE '{ALT_PREFIX}%')"
        )
    elif strategy != "all":
        clauses.append("s.model_version = :strat")
        params["strat"] = f"{ALT_PREFIX}{strategy}"

    if as_of:
        clauses.append("s.as_of_date = :d")
        params["d"] = as_of
    else:
        # La date la plus recente PARMI les signaux retenus : sans cela, un
        # signal alternatif emis plus tard masquerait ceux du modele.
        if strategy is None:
            sub = (
                f"SELECT MAX(as_of_date) FROM signals WHERE "
                f"model_version IS NULL OR model_version "
                f"NOT LIKE '{ALT_PREFIX}%'"
            )
        elif strategy == "all":
            sub = "SELECT MAX(as_of_date) FROM signals"
        else:
            sub = (
                f"SELECT MAX(as_of_date) FROM signals "
                f"WHERE model_version = '{ALT_PREFIX}' || :strat"
            )
        clauses.append(f"s.as_of_date = ({sub})")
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
    strategy: str | None = Query(
        None,
        description="momentum, tortues, aveugle, ou 'all'. "
                    "Par defaut : le modele ML seul.",
    ),
):
    """Signaux d'une seance (par defaut la plus recente)."""
    return await _fetch_signals(as_of, action, min_probability, strategy)


@router.get("/buy", response_model=list[SignalOut])
async def buy_signals(
    as_of: date | None = None,
    strategy: str | None = Query(None),
):
    """Signaux d'achat de la derniere seance.

    Par defaut, uniquement ceux du modele ML : les strategies de
    comparaison ont leur propre parametre.
    """
    return await _fetch_signals(as_of=as_of, action="BUY", strategy=strategy)


@router.get("/strategies", response_model=list[dict])
async def list_strategies():
    """Strategies ayant emis des signaux, avec leur volume."""
    async with db_session() as session:
        rows = (
            await session.execute(
                text("""
                    SELECT COALESCE(model_version, 'ML') AS version,
                           COUNT(*) AS total,
                           MAX(as_of_date) AS derniere
                    FROM signals
                    WHERE action = 'BUY'
                    GROUP BY 1 ORDER BY 1
                """)
            )
        ).all()
    return [
        {
            "version": r[0],
            "key": r[0][len(ALT_PREFIX):] if r[0].startswith(ALT_PREFIX) else "ml",
            "is_model": not r[0].startswith(ALT_PREFIX),
            "signals": r[1],
            "last_date": r[2].isoformat() if r[2] else None,
        }
        for r in rows
    ]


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