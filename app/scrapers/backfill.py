"""Backfill historique des prix BRVM sur 10 ans.

⚠️ Module séparé du scraping quotidien — exécution one-shot ou périodique manuelle.

Stratégie multi-sources cascadée :
1. Sika Finance archives par date (HTTP simple, supporte historique)
2. Import CSV manuel (priorité absolue si fourni)
3. BRVM archives directes (à activer plus tard si une URL stable est trouvée)

Garanties :
- Idempotent : ré-exécutable sans doublons (UNIQUE constraint sur prices)
- Rate limited : 1 requête / 2 secondes par défaut pour ne pas se faire ban
- Logs détaillés + rapport de complétude par ticker

Usage CLI :
    python -m app.scrapers.backfill --start 2015-01-01 --end 2025-01-01
    python -m app.scrapers.backfill --csv my_history.csv
    python -m app.scrapers.backfill --tickers SNTS,SGBC,BICC --start 2020-01-01
"""

from __future__ import annotations

import argparse
import asyncio
import csv
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx

from app.core.database import db_session
from app.core.logging import configure_logging, get_logger
from app.repositories.prices import PriceRepository
from app.schemas.ingestion import DataSource, PriceData
from app.scrapers.base import random_user_agent
from app.scrapers.sika import SikaScraper

logger = get_logger(__name__)

DEFAULT_RATE_LIMIT_SECONDS = 2.0
SIKA_HISTORICAL_URL_TEMPLATE = (
    "https://www.sikafinance.com/marches/cotation_actions_brvm?date={date_str}"
)


@dataclass
class BackfillReport:
    """Rapport de complétude après backfill."""

    start_date: date
    end_date: date
    tickers_requested: list[str]
    days_attempted: int
    days_succeeded: int
    total_prices_inserted: int
    coverage_by_ticker: dict[str, dict[str, int]]
    errors: list[str]

    @property
    def overall_coverage_pct(self) -> float:
        if self.days_attempted == 0:
            return 0.0
        return self.days_succeeded / self.days_attempted * 100

    def to_dict(self) -> dict:
        return {
            "start_date": self.start_date.isoformat(),
            "end_date": self.end_date.isoformat(),
            "tickers_requested": self.tickers_requested,
            "days_attempted": self.days_attempted,
            "days_succeeded": self.days_succeeded,
            "overall_coverage_pct": round(self.overall_coverage_pct, 2),
            "total_prices_inserted": self.total_prices_inserted,
            "coverage_by_ticker": self.coverage_by_ticker,
            "errors_count": len(self.errors),
            "errors_sample": self.errors[:10],
        }


def _business_days(start: date, end: date) -> AsyncIterator[date]:
    """Génère les jours ouvrés (lun-ven) entre deux dates incluses."""

    async def _gen() -> AsyncIterator[date]:
        current = start
        while current <= end:
            if current.weekday() < 5:  # 0=lundi, 4=vendredi
                yield current
            current += timedelta(days=1)

    return _gen()


class HistoricalBackfiller:
    """Pilote le backfill multi-sources avec rate limiting."""

    def __init__(
        self,
        rate_limit_seconds: float = DEFAULT_RATE_LIMIT_SECONDS,
        tickers_filter: set[str] | None = None,
    ) -> None:
        self.rate_limit = rate_limit_seconds
        self.tickers_filter = {t.upper() for t in tickers_filter} if tickers_filter else None
        self._log = logger.bind(component="HistoricalBackfiller")

    async def backfill_range(
        self,
        start_date: date,
        end_date: date,
    ) -> BackfillReport:
        """Backfill via Sika sur une plage de dates."""
        report = BackfillReport(
            start_date=start_date,
            end_date=end_date,
            tickers_requested=sorted(self.tickers_filter) if self.tickers_filter else [],
            days_attempted=0,
            days_succeeded=0,
            total_prices_inserted=0,
            coverage_by_ticker={},
            errors=[],
        )

        self._log.info(
            "backfill_start",
            start=start_date.isoformat(),
            end=end_date.isoformat(),
            rate_limit_s=self.rate_limit,
        )

        async for trade_date in _business_days(start_date, end_date):
            report.days_attempted += 1
            try:
                prices = await self._fetch_sika_for_date(trade_date)
                if self.tickers_filter:
                    prices = [p for p in prices if p.ticker in self.tickers_filter]

                if prices:
                    async with db_session() as session:
                        repo = PriceRepository(session)
                        result = await repo.upsert_batch(prices)
                    report.days_succeeded += 1
                    report.total_prices_inserted += result["inserted"]

                    # Comptage par ticker
                    for p in prices:
                        bucket = report.coverage_by_ticker.setdefault(
                            p.ticker, {"days": 0, "prices": 0}
                        )
                        bucket["days"] += 1
                        bucket["prices"] += 1

                    self._log.info(
                        "backfill_day_ok",
                        date=trade_date.isoformat(),
                        prices=len(prices),
                    )
                else:
                    report.errors.append(f"{trade_date.isoformat()}: aucune donnée")
                    self._log.warning("backfill_day_empty", date=trade_date.isoformat())

            except Exception as exc:
                msg = f"{trade_date.isoformat()}: {type(exc).__name__}: {exc}"
                report.errors.append(msg)
                self._log.error("backfill_day_failed", date=trade_date.isoformat(), error=str(exc))

            # Rate limiting (politesse + anti-ban)
            await asyncio.sleep(self.rate_limit)

        self._log.info(
            "backfill_complete",
            days_ok=report.days_succeeded,
            days_total=report.days_attempted,
            coverage_pct=round(report.overall_coverage_pct, 2),
            total_inserted=report.total_prices_inserted,
            errors=len(report.errors),
        )
        return report

    async def _fetch_sika_for_date(self, trade_date: date) -> list[PriceData]:
        """Récupère les prix Sika pour une date donnée."""
        url = SIKA_HISTORICAL_URL_TEMPLATE.format(date_str=trade_date.strftime("%Y-%m-%d"))
        headers = {
            "User-Agent": random_user_agent(),
            "Accept-Language": "fr-FR,fr;q=0.9",
        }
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
            response = await client.get(url, headers=headers)
            response.raise_for_status()
            html = response.text

        # Réutilise le parser Sika existant
        scraper = SikaScraper()
        # Remplace la date courante par celle de l'archive
        return scraper.parse(html, trade_date=trade_date)

    async def backfill_from_csv(self, csv_path: Path) -> BackfillReport:
        """Import CSV — format attendu :
        ticker,trade_date,open,high,low,close,volume
        SNTS,2015-01-05,10000,10200,9800,10100,5000
        """
        report = BackfillReport(
            start_date=date.max,
            end_date=date.min,
            tickers_requested=sorted(self.tickers_filter) if self.tickers_filter else [],
            days_attempted=0,
            days_succeeded=0,
            total_prices_inserted=0,
            coverage_by_ticker={},
            errors=[],
        )

        if not csv_path.exists():
            raise FileNotFoundError(csv_path)

        batch: list[PriceData] = []
        batch_size = 500

        with csv_path.open() as f:
            reader = csv.DictReader(f)
            for row in reader:
                try:
                    ticker = row["ticker"].upper().strip()
                    if self.tickers_filter and ticker not in self.tickers_filter:
                        continue

                    trade_date = datetime.strptime(row["trade_date"], "%Y-%m-%d").date()
                    report.start_date = min(report.start_date, trade_date)
                    report.end_date = max(report.end_date, trade_date)

                    price = PriceData(
                        ticker=ticker,
                        trade_date=trade_date,
                        open_price=Decimal(row["open"]) if row.get("open") else None,
                        high_price=Decimal(row["high"]) if row.get("high") else None,
                        low_price=Decimal(row["low"]) if row.get("low") else None,
                        close_price=Decimal(row["close"]),
                        volume=int(row.get("volume") or 0),
                        source=DataSource.MANUAL,
                    )
                    batch.append(price)

                    if len(batch) >= batch_size:
                        async with db_session() as session:
                            repo = PriceRepository(session)
                            result = await repo.upsert_batch(batch)
                        report.total_prices_inserted += result["inserted"]
                        batch.clear()

                except (ValueError, KeyError) as exc:
                    report.errors.append(f"Ligne CSV invalide : {exc}")

            # Flush final
            if batch:
                async with db_session() as session:
                    repo = PriceRepository(session)
                    result = await repo.upsert_batch(batch)
                report.total_prices_inserted += result["inserted"]

        self._log.info("csv_backfill_done", inserted=report.total_prices_inserted)
        return report


# ----------------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------------
async def _main_async(args: argparse.Namespace) -> None:
    configure_logging()
    tickers = {t.strip() for t in args.tickers.split(",") if t.strip()} if args.tickers else None
    backfiller = HistoricalBackfiller(
        rate_limit_seconds=args.rate_limit,
        tickers_filter=tickers,
    )

    if args.csv:
        report = await backfiller.backfill_from_csv(Path(args.csv))
    else:
        start = datetime.strptime(args.start, "%Y-%m-%d").date()
        end = datetime.strptime(args.end, "%Y-%m-%d").date()
        report = await backfiller.backfill_range(start, end)

    import json

    print(json.dumps(report.to_dict(), indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill historique BRVM")
    parser.add_argument("--start", help="Date début (YYYY-MM-DD)")
    parser.add_argument("--end", help="Date fin (YYYY-MM-DD)")
    parser.add_argument("--csv", help="Chemin vers CSV à importer")
    parser.add_argument("--tickers", help="Liste de tickers (SNTS,SGBC,...) — optionnel")
    parser.add_argument(
        "--rate-limit",
        type=float,
        default=DEFAULT_RATE_LIMIT_SECONDS,
        help="Secondes entre requêtes (défaut: 2.0)",
    )
    args = parser.parse_args()

    if not args.csv and not (args.start and args.end):
        parser.error("--start/--end requis sauf si --csv est fourni")

    asyncio.run(_main_async(args))


if __name__ == "__main__":
    main()
