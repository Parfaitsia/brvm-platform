"""Scraping quotidien — lance par la tache planifiee Windows.

1. Scrape BRVM (primaire) + Sika (secondaire)
2. Validation croisee
3. Fusion : close/volume BRVM enrichis du high/low Sika
4. Persistance idempotente
5. Detection d'anomalies

Sortie : code 0 si des prix ont ete persistes, 1 sinon.
"""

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


class NoDataAvailable(RuntimeError):
    """Aucune source n'a pu fournir de prix (reseau coupe, sites down...)."""


async def run() -> int:
    """Retourne le nombre de prix persistes.

    Leve NoDataAvailable si aucune source n'a repondu — cas normal quand
    la machine n'a pas de connexion. Le script sort alors proprement en
    code 1 au lieu de planter sur une variable non definie.
    """
    started = datetime.now(UTC)
    logger.info("daily_scraping_start", time=started.isoformat())

    brvm_prices = []
    sika_prices = []

    # --- 1. Source primaire : BRVM officiel ---
    try:
        brvm_prices = await BRVMScraper(headless=True).fetch()
        logger.info("brvm_ok", count=len(brvm_prices))
    except Exception as exc:  # noqa: BLE001
        logger.error("brvm_failed", error=str(exc)[:300])

    # --- 2. Source secondaire : Sika ---
    try:
        sika_prices = await SikaScraper().fetch()
        logger.info("sika_ok", count=len(sika_prices))
    except Exception as exc:  # noqa: BLE001
        logger.error("sika_failed", error=str(exc)[:300])

    # --- 3. Selection de la source + fusion ---
    if brvm_prices and sika_prices:
        report = cross_validate(primary=brvm_prices, secondary=sika_prices)
        logger.info(
            "cross_validation",
            matched=len(report.matched_tickers),
            divergent=len(report.divergent_tickers),
        )
        final_prices = merge_prices(primary=brvm_prices, secondary=sika_prices)
    elif brvm_prices:
        final_prices = brvm_prices
        logger.warning("using_brvm_only", count=len(brvm_prices))
    elif sika_prices:
        final_prices = sika_prices
        logger.warning("using_sika_fallback", count=len(sika_prices))
    else:
        # GARDE-FOU : sans cette branche, final_prices n'existe pas et le
        # script plante avec UnboundLocalError (bug observe le 02/07/2026,
        # jour sans connexion Internet).
        logger.error("no_source_available")
        raise NoDataAvailable(
            "Aucune source de prix disponible (BRVM et Sika ont echoue). "
            "Verifier la connexion Internet."
        )

    if not final_prices:
        raise NoDataAvailable("Les scrapers ont repondu mais sans aucun prix.")

    # --- 4. Persistance ---
    async with db_session() as session:
        repo = PriceRepository(session)
        result = await repo.upsert_batch(final_prices)
    logger.info("persisted", **result)

    # --- 5. Anomalies ---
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
    code = 0
    try:
        count = await run()
        print(f"OK : {count} prix persistes")
    except NoDataAvailable as exc:
        # Echec attendu et explicite : pas de stack trace inutile dans le log
        logger.error("daily_scraping_no_data", reason=str(exc))
        print(f"ECHEC (pas de donnees) : {exc}")
        code = 1
    except Exception as exc:  # noqa: BLE001
        logger.exception("daily_scraping_fatal")
        print(f"ECHEC : {exc}")
        code = 1
    finally:
        await close_db()
    sys.exit(code)


if __name__ == "__main__":
    asyncio.run(main())