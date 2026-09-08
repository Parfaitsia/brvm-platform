"""Portefeuilles personnels : saisie manuelle des achats et ventes.

DIFFERENCE AVEC LES PORTEFEUILLES AUTOMATIQUES
----------------------------------------------
Les six portefeuilles existants sont pilotes par les strategies : ils
ouvrent et ferment seuls, pour comparer les approches. Ceux-ci sont les
TIENS : tu decides, tu saisis, le systeme calcule ou en est chaque
position selon les regles de la strategie (stop a cliquet, echeance).

Ils sont identifies par le marqueur MANUAL_MARKER dans leur description :
le schema n'a pas de colonne dediee, et cette convention evite une
migration.

ATTENTION — ces endpoints ECRIVENT en base. L'API n'a aucune
authentification : ne l'expose jamais au-dela de localhost.
"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, HTTPException
from sqlalchemy import text

from app.api.schemas import (
    ManualPortfolioOut,
    ManualPositionOut,
    PortfolioCreate,
    TradeIn,
)
from app.core.database import db_session
from app.ml.strategy import CONFIG
from app.services.trade_rules import stop_level

router = APIRouter(prefix="/api/v1/my-portfolio", tags=["mon portefeuille"])

MANUAL_MARKER = "[PERSONNEL]"
DEFAULT_USER_ID = 1
FEE = CONFIG["fee_rate"]
HOLDING_DAYS = CONFIG["holding_days"]
# En deca de cette marge, la position merite d'etre surveillee : un
# mouvement adverse modere suffirait a declencher le stop.
STOP_WATCH_PCT = 12.0


# ---------------------------------------------------------------------------
# Libelles courts des strategies, pour l'affichage
STRATEGY_LABELS = {
    "ml": "modèle",
    "momentum": "momentum",
    "tortues": "tortues",
    "swing": "swing",
    "aveugle": "aveugle",
}


async def _signals_by_ticker(session) -> dict[str, list[str]]:
    """Strategies signalant chaque titre a leur derniere emission.

    Chaque strategie a son propre calendrier : le momentum ne se prononce
    qu'une fois par trimestre, les Tortues tous les jours. On prend donc la
    derniere emission DE CHAQUE strategie, pas la derniere date globale.
    """
    rows = (
        await session.execute(
            text("""
                WITH derniere AS (
                    SELECT model_version, MAX(as_of_date) AS d
                    FROM signals WHERE action = 'BUY'
                    GROUP BY model_version
                )
                SELECT c.ticker, s.model_version
                FROM signals s
                JOIN companies c ON c.id = s.company_id
                JOIN derniere ON derniere.model_version = s.model_version
                             AND derniere.d = s.as_of_date
                WHERE s.action = 'BUY'
            """)
        )
    ).all()

    out: dict[str, list[str]] = {}
    for ticker, version in rows:
        key = (
            version[len("ALT-"):] if version and version.startswith("ALT-")
            else "ml"
        )
        label = STRATEGY_LABELS.get(key, key)
        entry = out.setdefault(ticker, [])
        if label not in entry:
            entry.append(label)
    for v in out.values():
        # Le modele en premier, le reste par ordre alphabetique
        v.sort(key=lambda x: (x != "modèle", x))
    return out


async def _load_positions(
    session, pid: int, signals: dict[str, list[str]]
) -> list[ManualPositionOut]:
    rows = (
        await session.execute(
            text("""
                SELECT p.id, c.ticker, c.name, c.sector, p.company_id,
                       p.opened_at::date, p.quantity, p.entry_price, p.notes
                FROM portfolio_positions p
                JOIN companies c ON c.id = p.company_id
                WHERE p.portfolio_id = :pid AND p.closed_at IS NULL
                ORDER BY p.opened_at
            """),
            {"pid": pid},
        )
    ).all()

    out: list[ManualPositionOut] = []
    for (pos_id, ticker, name, sector, cid, opened,
         qty, entry, notes) in rows:
        qty, entry = int(qty), float(entry)

        # Cours actuel, plus haut depuis l'entree, nombre de seances
        stats = (
            await session.execute(
                text("""
                    SELECT
                        (SELECT close_price FROM prices
                          WHERE company_id = :c
                          ORDER BY trade_date DESC LIMIT 1),
                        MAX(close_price), COUNT(*)
                    FROM prices
                    WHERE company_id = :c AND trade_date >= :d
                """),
                {"c": cid, "d": opened},
            )
        ).first()
        current = float(stats[0]) if stats and stats[0] else entry
        highest = float(stats[1]) if stats and stats[1] else entry
        sessions = int(stats[2] or 0)

        stop = stop_level(entry, highest)
        distance = (stop["niveau"] / current - 1) * 100 if current else 0.0
        remaining = max(0, HOLDING_DAYS - sessions)

        cost = qty * entry * (1 + FEE)
        proceeds = qty * current * (1 - FEE)
        latent = proceeds - cost

        by = signals.get(ticker, [])

        # Recommandation deduite des REGLES, pas d'une opinion
        if current <= stop["niveau"]:
            action, why = "VENDRE", "le stop est touché"
        elif remaining == 0:
            action, why = "VENDRE", f"échéance de {HOLDING_DAYS} séances atteinte"
        elif distance > -STOP_WATCH_PCT:
            action, why = (
                "SURVEILLER",
                f"le cours n'est qu'à {abs(distance):.0f} % du stop",
            )
        elif by:
            action = "CONSERVER"
            why = (
                f"toujours signalé par {len(by)} stratégies "
                f"({', '.join(by)})" if len(by) > 1
                else f"toujours signalé par le {by[0]}"
            )
        else:
            action, why = (
                "CONSERVER",
                "plus signalé par aucune stratégie, mais la règle est de "
                "tenir jusqu'au stop ou à l'échéance",
            )

        out.append(ManualPositionOut(
            id=pos_id, ticker=ticker, name=name, sector=sector,
            opened_at=opened, quantity=qty, entry_price=entry,
            current_price=current, highest_since_entry=highest,
            stop_level=stop["niveau"], stop_distance_pct=round(distance, 1),
            locked_gain_pct=round(stop["gain_verrouille"] * 100, 1),
            gain_pct=round(stop["gain_atteint"] * 100, 1),
            market_value=qty * current,
            unrealized_pnl=round(latent, 2),
            unrealized_pct=round(latent / cost * 100, 2) if cost else 0.0,
            sessions_held=sessions, sessions_remaining=remaining,
            still_signaled=bool(by), signaled_by=by,
            action=action, action_reason=why, notes=notes,
        ))
    return out


async def _build(session, row) -> ManualPortfolioOut:
    pid, name, desc, initial, cash = row
    signals = await _signals_by_ticker(session)
    positions = await _load_positions(session, pid, signals)

    closed = (
        await session.execute(
            text("""
                SELECT COUNT(*), COALESCE(SUM(realized_pnl_xof), 0),
                       COUNT(*) FILTER (WHERE realized_pnl_xof > 0)
                FROM portfolio_positions
                WHERE portfolio_id = :pid AND closed_at IS NOT NULL
            """),
            {"pid": pid},
        )
    ).first()

    market = sum(p.market_value for p in positions)
    total = float(cash) + market
    n_closed = int(closed[0])

    return ManualPortfolioOut(
        id=pid, name=name,
        description=(desc or "").replace(MANUAL_MARKER, "").strip(),
        initial_capital=float(initial), cash=float(cash),
        market_value=market, total_value=total,
        performance_pct=round((total - float(initial)) / float(initial) * 100, 2)
        if initial else 0.0,
        realized_pnl=float(closed[1]),
        unrealized_pnl=round(sum(p.unrealized_pnl for p in positions), 2),
        positions=positions,
        closed_count=n_closed,
        win_rate=round(int(closed[2]) / n_closed * 100, 1) if n_closed else None,
    )


# ---------------------------------------------------------------------------
@router.get("", response_model=list[ManualPortfolioOut])
async def list_my_portfolios():
    """Portefeuilles personnels, avec l'etat de chaque position."""
    async with db_session() as session:
        rows = (
            await session.execute(
                text("""
                    SELECT id, name, description, initial_capital_xof,
                           current_cash_xof
                    FROM portfolios
                    WHERE is_active IS TRUE AND description LIKE :marker
                    ORDER BY created_at
                """),
                {"marker": f"%{MANUAL_MARKER}%"},
            )
        ).all()
        return [await _build(session, r) for r in rows]


@router.get("/holdings", response_model=dict[str, list[dict]])
async def holdings():
    """Titres detenus dans les portefeuilles personnels, par ticker.

    Permet a l'onglet Marche de signaler, sur chaque carte, si le titre
    est deja en portefeuille et depuis quand.
    """
    async with db_session() as session:
        rows = (
            await session.execute(
                text("""
                    SELECT c.ticker, pf.id, pf.name, p.quantity,
                           p.entry_price, p.opened_at::date
                    FROM portfolio_positions p
                    JOIN companies c ON c.id = p.company_id
                    JOIN portfolios pf ON pf.id = p.portfolio_id
                    WHERE p.closed_at IS NULL
                      AND pf.is_active IS TRUE
                      AND pf.description LIKE :m
                    ORDER BY p.opened_at
                """),
                {"m": f"%{MANUAL_MARKER}%"},
            )
        ).all()

    out: dict[str, list[dict]] = {}
    for ticker, pf_id, pf_name, qty, entry, opened in rows:
        out.setdefault(ticker, []).append({
            "portfolio_id": pf_id,
            "portfolio_name": pf_name,
            "quantity": int(qty),
            "entry_price": float(entry),
            "opened_at": opened.isoformat(),
        })
    return out


@router.post("", response_model=ManualPortfolioOut, status_code=201)
async def create_portfolio(payload: PortfolioCreate):
    """Cree un portefeuille personnel."""
    async with db_session() as session:
        exists = (
            await session.execute(
                text("SELECT 1 FROM portfolios WHERE user_id = :u AND name = :n"),
                {"u": DEFAULT_USER_ID, "n": payload.name},
            )
        ).scalar()
        if exists:
            raise HTTPException(409, f"Un portefeuille « {payload.name} » existe déjà")

        pid = (
            await session.execute(
                text("""
                    INSERT INTO portfolios
                        (user_id, name, description, initial_capital_xof,
                         current_cash_xof, benchmark_ticker)
                    VALUES (:u, :n, :d, :c, :c, 'BRVMC')
                    RETURNING id
                """),
                {
                    "u": DEFAULT_USER_ID, "n": payload.name,
                    "d": f"{MANUAL_MARKER} {payload.description or ''}".strip(),
                    "c": int(payload.capital),
                },
            )
        ).scalar()

        row = (
            await session.execute(
                text("""
                    SELECT id, name, description, initial_capital_xof,
                           current_cash_xof FROM portfolios WHERE id = :i
                """),
                {"i": pid},
            )
        ).first()
        return await _build(session, row)


@router.post("/{portfolio_id}/buy", response_model=ManualPortfolioOut)
async def buy(portfolio_id: int, trade: TradeIn):
    """Enregistre un achat."""
    async with db_session() as session:
        pf = (
            await session.execute(
                text("""
                    SELECT id, name, description, initial_capital_xof,
                           current_cash_xof FROM portfolios
                    WHERE id = :i AND description LIKE :m
                """),
                {"i": portfolio_id, "m": f"%{MANUAL_MARKER}%"},
            )
        ).first()
        if not pf:
            raise HTTPException(404, "Portefeuille personnel introuvable")

        cid = (
            await session.execute(
                text("SELECT id FROM companies WHERE ticker = :t"),
                {"t": trade.ticker.upper()},
            )
        ).scalar()
        if cid is None:
            raise HTTPException(404, f"Titre {trade.ticker.upper()} inconnu")

        cost = trade.quantity * trade.price * (1 + FEE)
        if cost > float(pf[4]):
            raise HTTPException(
                400,
                f"Liquidités insuffisantes : {cost:,.0f} FCFA nécessaires "
                f"(frais inclus), {float(pf[4]):,.0f} disponibles",
            )

        stop = stop_level(trade.price)
        await session.execute(
            text("""
                INSERT INTO portfolio_positions
                    (portfolio_id, company_id, opened_at, quantity,
                     entry_price, stop_loss, fees_xof, notes)
                VALUES (:pid, :c, :d, :q, :px, :stop, :fees, :notes)
            """),
            {
                "pid": portfolio_id, "c": cid,
                "d": trade.trade_date or date.today(),
                "q": trade.quantity, "px": trade.price,
                "stop": stop["niveau"],
                "fees": round(trade.quantity * trade.price * FEE, 2),
                "notes": trade.notes,
            },
        )
        await session.execute(
            text("""
                UPDATE portfolios
                SET current_cash_xof = current_cash_xof - :c, updated_at = NOW()
                WHERE id = :i
            """),
            {"c": int(cost), "i": portfolio_id},
        )

        row = (
            await session.execute(
                text("""
                    SELECT id, name, description, initial_capital_xof,
                           current_cash_xof FROM portfolios WHERE id = :i
                """),
                {"i": portfolio_id},
            )
        ).first()
        return await _build(session, row)


@router.post("/{portfolio_id}/sell/{position_id}", response_model=ManualPortfolioOut)
async def sell(portfolio_id: int, position_id: int, trade: TradeIn):
    """Cloture une position."""
    async with db_session() as session:
        pos = (
            await session.execute(
                text("""
                    SELECT quantity, entry_price FROM portfolio_positions
                    WHERE id = :i AND portfolio_id = :pid AND closed_at IS NULL
                """),
                {"i": position_id, "pid": portfolio_id},
            )
        ).first()
        if not pos:
            raise HTTPException(404, "Position introuvable ou déjà clôturée")

        qty, entry = int(pos[0]), float(pos[1])
        proceeds = qty * trade.price * (1 - FEE)
        pnl = proceeds - qty * entry * (1 + FEE)

        await session.execute(
            text("""
                UPDATE portfolio_positions
                SET closed_at = :d, exit_price = :px,
                    realized_pnl_xof = :pnl,
                    fees_xof = fees_xof + :fee,
                    notes = COALESCE(notes, '') || ' | vente manuelle'
                WHERE id = :i
            """),
            {
                "d": trade.trade_date or date.today(), "px": trade.price,
                "pnl": round(pnl, 2),
                "fee": round(qty * trade.price * FEE, 2), "i": position_id,
            },
        )
        await session.execute(
            text("""
                UPDATE portfolios
                SET current_cash_xof = current_cash_xof + :p, updated_at = NOW()
                WHERE id = :i
            """),
            {"p": int(proceeds), "i": portfolio_id},
        )

        row = (
            await session.execute(
                text("""
                    SELECT id, name, description, initial_capital_xof,
                           current_cash_xof FROM portfolios WHERE id = :i
                """),
                {"i": portfolio_id},
            )
        ).first()
        return await _build(session, row)


@router.delete("/{portfolio_id}", status_code=204)
async def delete_portfolio(portfolio_id: int):
    """Desactive un portefeuille personnel. Les positions sont conservees."""
    async with db_session() as session:
        res = await session.execute(
            text("""
                UPDATE portfolios SET is_active = FALSE, updated_at = NOW()
                WHERE id = :i AND description LIKE :m
                RETURNING id
            """),
            {"i": portfolio_id, "m": f"%{MANUAL_MARKER}%"},
        )
        if res.scalar() is None:
            raise HTTPException(404, "Portefeuille personnel introuvable")