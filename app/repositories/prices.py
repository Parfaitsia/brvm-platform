"""Repository prix — acces DB idempotent et resilient.

RESILIENCE : chaque upsert est encapsule dans un SAVEPOINT
(session.begin_nested()). Si une ligne viole une contrainte, seule
cette ligne est annulee ; les autres continuent d'etre inserees.
Sans ca, PostgreSQL invalide toute la transaction des la premiere erreur.

JOURS FERIES : deux protections complementaires, appliquees ici car
upsert_batch est le point de passage OBLIGE de toutes les ecritures —
scraping quotidien, rattrapage historique, ou tout futur import.

1. Le CALENDRIER officiel de la BRVM (app/services/market_calendar.py).
   Fiable et sans ambiguite, mais les fetes musulmanes y sont mobiles a
   un jour pres.

2. La COMPARAISON a la seance precedente, qui rattrape les dates mobiles
   et les fermetures exceptionnelles non prevues au calendrier. Elle
   exige au moins 20 titres comparables : elle ne mord donc pas sur le
   rattrapage historique, qui envoie un seul ticker a la fois.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models.market import Company, Price
from app.schemas.ingestion import PriceData
from app.services.market_calendar import (
    has_calendar,
    holiday_name,
    is_holiday,
)

logger = get_logger(__name__)

# Une seance dont plus de 95 % des titres ont un cours ET un volume
# identiques a la precedente n'est pas une nouvelle seance.
#
# Le seuil laisse passer une seance tres calme : mesure sur donnees de
# controle, 41 titres identiques sur 47 (87 %) sont acceptes.
MAX_IDENTICAL_RATIO = 0.95
# En deca de ce nombre de titres comparables, la comparaison n'est pas
# concluante : on laisse passer.
MIN_COMPARABLE = 20


class PriceRepository:
    """CRUD + upsert sur la table prices."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_company_id_by_ticker(self, ticker: str) -> int | None:
        """Resout un ticker en company_id, actif uniquement."""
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
        """Cree la societe si absente (bootstrap scraping).

        La recherche ignore is_active, contrairement a
        get_company_id_by_ticker : une societe DESACTIVEE existe toujours
        en base, et tenter de l'inserer violerait la contrainte d'unicite
        sur le ticker.

        C'etait le cas de MOVI, desactive en juillet 2026 car la BRVM ne
        le cote pas : chaque scraping produisait une erreur
        upsert_price_failed sans consequence mais qui polluait les
        journaux.
        """
        existing = (
            await self.session.execute(
                select(Company.id).where(Company.ticker == ticker.upper())
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing

        stmt = (
            insert(Company)
            .values(
                ticker=ticker.upper(),
                name=name or ticker.upper(),
                country=country,
                is_active=True,
            )
            .on_conflict_do_nothing(index_elements=["ticker"])
            .returning(Company.id)
        )
        company_id = (await self.session.execute(stmt)).scalar_one_or_none()
        if company_id is None:
            # Insertion ignoree par le ON CONFLICT : une transaction
            # concurrente l'a creee entre-temps. On relit.
            company_id = (
                await self.session.execute(
                    select(Company.id).where(Company.ticker == ticker.upper())
                )
            ).scalar_one()
        else:
            logger.info("company_created", ticker=ticker.upper())
        return company_id

    # ------------------------------------------------------------------
    async def _duplicate_dates(self, prices: list[PriceData]) -> set[date]:
        """Dates du lot qui reproduisent la seance precedente.

        Le lot peut contenir plusieurs dates — le rattrapage historique
        envoie un mois entier par ticker. On evalue chaque date
        separement : seules les seances dupliquees sont ecartees.

        Une date est jugee dupliquee si, comparee a la derniere seance
        ANTERIEURE deja en base, plus de MAX_IDENTICAL_RATIO des titres
        ont le meme cours et le meme volume.
        """
        by_date: dict[date, dict[str, tuple[float, int]]] = defaultdict(dict)
        for p in prices:
            by_date[p.trade_date][p.ticker.upper()] = (
                float(p.close_price),
                int(p.volume or 0),
            )

        duplicates: set[date] = set()
        for trade_date, incoming in by_date.items():
            rows = (
                await self.session.execute(
                    text("""
                        SELECT c.ticker, p.close_price, p.volume
                        FROM prices p
                        JOIN companies c ON c.id = p.company_id
                        WHERE p.trade_date = (
                            SELECT MAX(trade_date) FROM prices
                            WHERE trade_date < :d
                        )
                    """),
                    {"d": trade_date},
                )
            ).all()
            if not rows:
                continue

            before = {r[0].upper(): (float(r[1]), int(r[2] or 0)) for r in rows}
            comparable = identical = 0
            for ticker, (close, volume) in incoming.items():
                ref = before.get(ticker)
                if ref is None:
                    continue
                comparable += 1
                if abs(close - ref[0]) < 1e-6 and volume == ref[1]:
                    identical += 1

            if comparable < MIN_COMPARABLE:
                continue
            ratio = identical / comparable
            if ratio >= MAX_IDENTICAL_RATIO:
                duplicates.add(trade_date)
                logger.warning(
                    "session_duplicate_skipped",
                    date=str(trade_date),
                    identical=identical,
                    comparable=comparable,
                    ratio=round(ratio, 3),
                )
        return duplicates

    # ------------------------------------------------------------------
    async def upsert_batch(
        self, prices: list[PriceData], allow_duplicate: bool = False
    ) -> dict[str, int]:
        """Insere/met a jour un lot de prix, ligne par ligne avec SAVEPOINT.

        Une ligne invalide (contrainte violee) est ignoree et loggee, sans
        empecher les autres de passer.

        Les seances qui reproduisent la precedente sont ecartees, sauf si
        allow_duplicate=True — reserve au cas ou une seance reellement
        atone serait refusee a tort.

        Retourne : {"inserted": n, "updated": n, "skipped": n}
        """
        inserted = 0
        updated = 0
        skipped = 0

        # 1. Jours feries du calendrier officiel
        holidays: set[date] = set()
        if not allow_duplicate:
            for p in prices:
                d = p.trade_date
                if d in holidays:
                    continue
                if not has_calendar(d.year):
                    # Annee non renseignee : on ne bloque pas, la
                    # comparaison prendra le relais.
                    continue
                if is_holiday(d):
                    holidays.add(d)
                    logger.warning(
                        "holiday_skipped",
                        date=str(d),
                        motif=holiday_name(d),
                    )

        # 2. Seances reproduisant la precedente (dates mobiles,
        #    fermetures exceptionnelles)
        duplicate_dates: set[date] = (
            set() if allow_duplicate else await self._duplicate_dates(
                [p for p in prices if p.trade_date not in holidays]
            )
        )
        excluded = holidays | duplicate_dates

        for price_data in prices:
            if price_data.trade_date in excluded:
                skipped += 1
                continue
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
            "upsert_batch_done",
            inserted=inserted,
            updated=updated,
            skipped=skipped,
            holidays=[str(d) for d in sorted(holidays)] or None,
            duplicate_dates=[str(d) for d in sorted(duplicate_dates)] or None,
        )
        return {"inserted": inserted, "updated": updated, "skipped": skipped}

    # ------------------------------------------------------------------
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

    async def detect_anomalies(
        self, ticker: str, lookback_days: int = 30
    ) -> list[dict]:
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