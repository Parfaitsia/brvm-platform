"""Script de scraping quotidien — lance par la tache planifiee Windows."""

import asyncio
import sys
from datetime import UTC, datetime

from app.core.database import close_db, db_session
from app.core.logging import configure_logging, get_logger
from app.repositories.prices import PriceRepository
from app.scrapers.brvm import BRVMScraper
from app.scrapers.sika import SikaScraper
from app.services.cross_validation import cross_validate
from app.services.price_merge import merge_prices

configure_logging()
logger = get_logger("daily_scraping")


async def run() -> int:
    """Retourne le nombre de prix persistes. Leve une exception si echec total."""
    started = datetime.now(UTC)
    logger.info("daily_scraping_start", time=started.isoformat())

    brvm_prices = []
    sika_prices = []

    # 1. BRVM (primaire)
    try:
        brvm_prices = await BRVMScraper(headless=True).fetch()
        logger.info("brvm_ok", count=len(brvm_prices))
    except Exception as exc:  # noqa: BLE001
        logger.error("brvm_failed", error=str(exc))

    # 2. Sika (secondaire)
    try:
        sika_prices = await SikaScraper().fetch()
        logger.info("sika_ok", count=len(sika_prices))
    except Exception as exc:  # noqa: BLE001
        logger.error("sika_failed", error=str(exc))

    # 3. Choix de la source + validation croisee
   # 3. Choix de la source + validation croisee + fusion high/low
    if brvm_prices and sika_prices:
        report = cross_validate(primary=brvm_prices, secondary=sika_prices)
        logger.info(
            "cross_validation",
            matched=len(report.matched_tickers),
            divergent=len(report.divergent_tickers),
        )
        # Fusion : BRVM primaire enrichi avec high/low de Sika
        final_prices = merge_prices(primary=brvm_prices, secondary=sika_prices)
    elif brvm_prices:
        final_prices = brvm_prices
        logger.warning("using_brvm_only")
    elif sika_prices:
        final_prices = sika_prices
        logger.warning("using_sika_fallback")

    # 4. Persistance
    async with db_session() as session:
        repo = PriceRepository(session)
        result = await repo.upsert_batch(final_prices)
    logger.info("persisted", **result)

    # 5. Detection anomalies
    tickers = {p.ticker for p in final_prices}
    total_anomalies = 0
    async with db_session() as session:
        repo = PriceRepository(session)
        for ticker in tickers:
            anomalies = await repo.detect_anomalies(ticker, lookback_days=30)
            total_anomalies += len(anomalies)
    if total_anomalies:
        logger.warning("anomalies_found", count=total_anomalies)

    duration = (datetime.now(UTC) - started).total_seconds()
    logger.info(
        "daily_scraping_done",
        persisted=result["inserted"],
        anomalies=total_anomalies,
        duration_s=round(duration, 1),
    )
    return result["inserted"]


async def main() -> None:
    try:
        count = await run()
        print(f"OK : {count} prix persistes")
        await close_db()
        sys.exit(0)
    except Exception as exc:  # noqa: BLE001
        logger.exception("daily_scraping_fatal")
        print(f"ECHEC : {exc}")
        await close_db()
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())