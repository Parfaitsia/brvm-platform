"""Repository prix — acces DB idempotent et resilient.

RESILIENCE : chaque upsert est encapsule dans un SAVEPOINT
(session.begin_nested()). Si une ligne viole une contrainte, seule
cette ligne est annulee ; les autres continuent d'etre inserees.
Sans ca, PostgreSQL invalide toute la transaction des la premiere erreur.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models.market import Company, Price
from app.schemas.ingestion import PriceData

logger = get_logger(__name__)


class PriceRepository:
    """CRUD + upsert sur la table prices."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_company_id_by_ticker(self, ticker: str) -> int | None:
        """Resout un ticker en company_id. Retourne None si absent."""
        stmt = select(Company.id).where(
            Company.ticker == ticker.upper(), Company.is_active.is_(True)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def ensure_company(
        self,
        ticker: str,
        name: str | None = None,
        country: str = "CIV",
    ) -> int:
        """Cree la societe si absente (bootstrap scraping)."""
        existing = await self.get_company_id_by_ticker(ticker)
        if existing is not None:
            return existing

        company = Company(
            ticker=ticker.upper(),
            name=name or ticker.upper(),
            country=country,
            is_active=True,
        )
        self.session.add(company)
        await self.session.flush()
        logger.warning("company_auto_created", ticker=ticker, company_id=company.id)
        return company.id

    async def upsert_batch(self, prices: list[PriceData]) -> dict[str, int]:
        """Insere/met a jour un lot de prix, ligne par ligne avec SAVEPOINT.

        Une ligne invalide (contrainte violee) est ignoree et loggee, sans
        empecher les autres de passer.

        Retourne : {"inserted": n, "updated": n, "skipped": n}
        """
        inserted = 0
        updated = 0
        skipped = 0

        for price_data in prices:
            try:
                # SAVEPOINT : isole cette ligne du reste de la transaction
                async with self.session.begin_nested():
                    company_id = await self.ensure_company(price_data.ticker)

                    stmt = insert(Price).values(
                        company_id=company_id,
                        trade_date=price_data.trade_date,
                        open_price=price_data.open_price,
                        high_price=price_data.high_price,
                        low_price=price_data.low_price,
                        close_price=price_data.close_price,
                        previous_close=price_data.previous_close,
                        volume=price_data.volume,
                        value_xof=price_data.value_xof,
                        num_trades=price_data.num_trades,
                        vwap=price_data.vwap,
                        source=price_data.source.value,
                        raw_payload=price_data.raw_payload,
                    )
                    stmt = stmt.on_conflict_do_update(
                        index_elements=["company_id", "trade_date"],
                        set_={
                            "close_price": stmt.excluded.close_price,
                            "open_price": stmt.excluded.open_price,
                            "high_price": stmt.excluded.high_price,
                            "low_price": stmt.excluded.low_price,
                            "volume": stmt.excluded.volume,
                            "previous_close": stmt.excluded.previous_close,
                            "source": stmt.excluded.source,
                            "raw_payload": stmt.excluded.raw_payload,
                        },
                    ).returning(Price.id)

                    await self.session.execute(stmt)
                    inserted += 1

            except Exception as exc:  # noqa: BLE001
                skipped += 1
                logger.error(
                    "upsert_price_failed",
                    ticker=price_data.ticker,
                    date=str(price_data.trade_date),
                    close=str(price_data.close_price),
                    high=str(price_data.high_price),
                    low=str(price_data.low_price),
                    error=str(exc)[:200],
                )

        await self.session.flush()
        logger.info(
            "upsert_batch_done", inserted=inserted, updated=updated, skipped=skipped
        )
        return {"inserted": inserted, "updated": updated, "skipped": skipped}

    async def get_latest_price(self, ticker: str) -> Price | None:
        """Dernier prix connu pour un ticker."""
        stmt = (
            select(Price)
            .join(Company)
            .where(Company.ticker == ticker.upper())
            .order_by(Price.trade_date.desc())
            .limit(1)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_prices_range(
        self,
        ticker: str,
        start_date: date,
        end_date: date,
    ) -> list[Price]:
        """Recupere les prix entre deux dates pour un ticker."""
        stmt = (
            select(Price)
            .join(Company)
            .where(
                Company.ticker == ticker.upper(),
                Price.trade_date >= start_date,
                Price.trade_date <= end_date,
            )
            .order_by(Price.trade_date.asc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def detect_anomalies(self, ticker: str, lookback_days: int = 30) -> list[dict]:
        """Detecte variations extremes et volumes nuls prolonges.

        GARDE-FOU : ne compare que des seances REELLEMENT consecutives
        (ecart <= 5 jours calendaires). Sinon un trou dans l'historique
        serait interprete a tort comme une variation journaliere extreme.
        """
        stmt = (
            select(Price)
            .join(Company)
            .where(Company.ticker == ticker.upper())
            .order_by(Price.trade_date.desc())
            .limit(lookback_days)
        )
        result = await self.session.execute(stmt)
        prices = list(result.scalars().all())

        anomalies: list[dict] = []
        threshold_pct = Decimal("0.30")
        max_gap_days = 5  # tolere un week-end + jours feries

        for i in range(len(prices) - 1):
            curr = prices[i]
            prev = prices[i + 1]

            # Ignore si les deux seances ne sont pas rapprochees
            gap = (curr.trade_date - prev.trade_date).days
            if gap > max_gap_days:
                continue

            if prev.close_price == 0:
                continue
            change = abs(curr.close_price - prev.close_price) / prev.close_price
            if change > threshold_pct:
                anomalies.append(
                    {
                        "type": "EXTREME_VARIATION",
                        "ticker": ticker,
                        "date": curr.trade_date.isoformat(),
                        "gap_days": gap,
                        "change_pct": float(change * 100),
                        "from_price": float(prev.close_price),
                        "to_price": float(curr.close_price),
                    }
                )

        zero_streak = 0
        for p in prices:
            if p.volume == 0:
                zero_streak += 1
            else:
                if zero_streak >= 5:
                    anomalies.append(
                        {
                            "type": "ZERO_VOLUME_STREAK",
                            "ticker": ticker,
                            "ended_at": p.trade_date.isoformat(),
                            "streak_days": zero_streak,
                        }
                    )
                zero_streak = 0

        if anomalies:
            logger.warning("anomalies_detected", ticker=ticker, count=len(anomalies))
        return anomalies