"""Endpoints signaux et predictions."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import text

from app.api.schemas import PredictionOut, SignalOut
from app.core.database import db_session
from app.services.trade_rules import rules_for, stop_level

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
            # :strat contient DEJA le prefixe (voir plus haut) : le
            # concatener une seconde fois cherchait 'ALT-ALT-swing'.
            sub = "SELECT MAX(as_of_date) FROM signals WHERE model_version = :strat"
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


@router.get("/rules", response_model=dict)
async def trading_rules(
    strategy: str = Query("ml", description="ml, momentum, tortues, swing, aveugle"),
    entry_price: float | None = Query(None, ge=0),
):
    """Regles d'entree et de sortie d'une strategie.

    Repond a trois questions que les signaux seuls ne couvrent pas :
    quand acheter, quand vendre, et ce qui declenche le signal.
    """
    return rules_for(strategy, entry_price)


@router.get("/stop-level", response_model=dict)
async def compute_stop(
    entry_price: float = Query(..., gt=0),
    highest: float | None = Query(None, gt=0),
):
    """Niveau de stop courant et gain deja verrouille."""
    return stop_level(entry_price, highest)


@router.get("/strategies", response_model=list[dict])
async def list_strategies():
    """Strategies ayant emis des signaux, avec leur volume.

    Les versions successives du modele (v1.0.0, v1.1.0...) sont regroupees
    en une seule entree : ce sont le meme systeme, pas des strategies
    differentes.
    """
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

    grouped: dict[str, dict] = {}
    for version, total, derniere in rows:
        is_alt = version.startswith(ALT_PREFIX)
        key = version[len(ALT_PREFIX):] if is_alt else "ml"
        entry = grouped.setdefault(key, {
            "key": key,
            "is_model": not is_alt,
            "signals": 0,
            "last_date": None,
            "versions": [],
        })
        entry["signals"] += total
        entry["versions"].append(version)
        iso = derniere.isoformat() if derniere else None
        if iso and (entry["last_date"] is None or iso > entry["last_date"]):
            entry["last_date"] = iso

    # Le modele en premier, les strategies de comparaison ensuite
    out = sorted(
        grouped.values(),
        key=lambda e: (not e["is_model"], e["key"]),
    )
    for e in out:
        e["version"] = ", ".join(sorted(e.pop("versions")))
    return out