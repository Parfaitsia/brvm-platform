"""Endpoints portefeuilles papier."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from sqlalchemy import text

from app.api.schemas import PortfolioOut, PositionOut
from app.core.database import db_session
from app.ml.strategy import CONFIG

router = APIRouter(prefix="/api/v1/portfolio", tags=["portfolio"])

FEE = CONFIG["fee_rate"]


async def _load(session, where: str = "", params: dict | None = None) -> list[PortfolioOut]:
    rows = (
        await session.execute(
            text(f"""
                SELECT id, name, description, initial_capital_xof, current_cash_xof
                FROM portfolios
                WHERE is_active IS TRUE {where}
                ORDER BY initial_capital_xof DESC
            """),
            params or {},
        )
    ).all()

    out: list[PortfolioOut] = []
    for pid, name, desc, initial, cash in rows:
        initial, cash = float(initial), float(cash)

        pos_rows = (
            await session.execute(
                text("""
                    SELECT c.ticker, c.name, p.opened_at::date, p.quantity,
                           p.entry_price, p.stop_loss,
                           (SELECT close_price FROM prices pr
                             WHERE pr.company_id = p.company_id
                             ORDER BY pr.trade_date DESC LIMIT 1) AS last_px
                    FROM portfolio_positions p
                    JOIN companies c ON c.id = p.company_id
                    WHERE p.portfolio_id = :pid AND p.closed_at IS NULL
                    ORDER BY p.opened_at, c.ticker
                """),
                {"pid": pid},
            )
        ).all()

        positions: list[PositionOut] = []
        market_value = 0.0
        for tk, cname, opened, qty, entry, stop, last in pos_rows:
            qty, entry = int(qty), float(entry)
            last = float(last) if last is not None else entry
            stop = float(stop) if stop is not None else None
            market_value += qty * last

            cost = qty * entry * (1 + FEE)
            proceeds = qty * last * (1 - FEE)
            latent = proceeds - cost
            to_stop = ((stop / last - 1) * 100) if stop and last else None

            positions.append(PositionOut(
                ticker=tk, name=cname, opened_at=opened, quantity=qty,
                entry_price=entry, current_price=last, stop_loss=stop,
                market_value=qty * last,
                unrealized_pnl=round(latent, 2),
                unrealized_pct=round(latent / cost * 100, 2) if cost else 0.0,
                distance_to_stop_pct=round(to_stop, 1) if to_stop is not None else None,
            ))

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
        n_closed, realized, wins = int(closed[0]), float(closed[1]), int(closed[2])

        total = cash + market_value
        out.append(PortfolioOut(
            id=pid, name=name, description=desc,
            initial_capital=initial, cash=cash, market_value=market_value,
            total_value=total,
            performance_pct=round((total - initial) / initial * 100, 2) if initial else 0.0,
            realized_pnl=realized,
            unrealized_pnl=round(sum(p.unrealized_pnl for p in positions), 2),
            positions=positions,
            closed_count=n_closed,
            win_rate=round(wins / n_closed * 100, 1) if n_closed else None,
        ))
    return out


@router.get("", response_model=list[PortfolioOut])
async def list_portfolios():
    """Tous les portefeuilles actifs avec leurs positions ouvertes."""
    async with db_session() as session:
        return await _load(session)


@router.get("/{portfolio_id}", response_model=PortfolioOut)
async def get_portfolio(portfolio_id: int):
    """Un portefeuille precis."""
    async with db_session() as session:
        found = await _load(session, "AND id = :id", {"id": portfolio_id})
    if not found:
        raise HTTPException(404, f"Portefeuille {portfolio_id} introuvable")
    return found[0]
