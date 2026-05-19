"""Pipeline Prefect `daily_ingestion`.

Chaîne :
1. Scrape BRVM officiel (primaire)
2. Scrape Sika (secondaire)
3. Validation croisée des prix
4. Upsert en DB
5. Détection anomalies sur les nouveaux prix
6. Émission risk_events si nécessaire

Schedule : tous les jours ouvrés 18h15 GMT.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

from prefect import flow, get_run_logger, task
from prefect.tasks import task_input_hash

from app.core.database import db_session
from app.core.logging import configure_logging
from app.repositories.prices import PriceRepository
from app.schemas.ingestion import PriceData
from app.scrapers.base import ScraperError
from app.scrapers.brvm import BRVMScraper
from app.scrapers.sika import SikaScraper
from app.services.cross_validation import cross_validate

configure_logging()


@task(
    name="scrape_brvm",
    retries=3,
    retry_delay_seconds=[30, 60, 120],
    cache_key_fn=task_input_hash,
    cache_expiration=timedelta(hours=2),
)
async def scrape_brvm_task() -> list[PriceData]:
    """Scrape prix BRVM officiel — retry géré par Prefect."""
    log = get_run_logger()
    scraper = BRVMScraper()
    try:
        items = await scraper.fetch()
        log.info(f"BRVM scraped {len(items)} prices")
        return items
    except ScraperError as exc:
        log.error(f"BRVM scrape failed: {exc}")
        raise


@task(
    name="scrape_sika",
    retries=3,
    retry_delay_seconds=[15, 30, 60],
)
async def scrape_sika_task() -> list[PriceData]:
    """Scrape prix Sika — source secondaire."""
    log = get_run_logger()
    scraper = SikaScraper()
    try:
        items = await scraper.fetch()
        log.info(f"Sika scraped {len(items)} prices")
        return items
    except ScraperError as exc:
        log.error(f"Sika scrape failed: {exc}")
        raise


@task(name="cross_validate_prices")
def validate_task(brvm: list[PriceData], sika: list[PriceData]) -> list[PriceData]:
    """Choisit la source primaire (BRVM si dispo, Sika sinon) après validation."""
    log = get_run_logger()

    if brvm and sika:
        report = cross_validate(primary=brvm, secondary=sika)
        log.info(
            f"Cross-validation: {len(report.matched_tickers)} matched, "
            f"{len(report.divergent_tickers)} divergent"
        )
        if report.has_critical_divergence:
            log.warning("Critical divergence detected — investigate sources")
        return brvm

    if brvm:
        log.info("Sika unavailable, using BRVM only")
        return brvm

    if sika:
        log.warning("BRVM unavailable, falling back to Sika exclusively")
        return sika

    raise RuntimeError("Aucune source de prix disponible — pipeline échoue")


@task(name="upsert_prices")
async def upsert_task(prices: list[PriceData]) -> dict[str, int]:
    """Persiste les prix en DB de manière idempotente."""
    log = get_run_logger()
    async with db_session() as session:
        repo = PriceRepository(session)
        result = await repo.upsert_batch(prices)
    log.info(f"Upsert: {result}")
    return result


@task(name="detect_anomalies")
async def detect_anomalies_task(prices: list[PriceData]) -> list[dict]:
    """Détecte anomalies sur chaque ticker ingéré."""
    log = get_run_logger()
    all_anomalies: list[dict] = []
    tickers = {p.ticker for p in prices}

    async with db_session() as session:
        repo = PriceRepository(session)
        for ticker in tickers:
            anomalies = await repo.detect_anomalies(ticker, lookback_days=30)
            all_anomalies.extend(anomalies)

    if all_anomalies:
        log.warning(f"Detected {len(all_anomalies)} anomalies")
    return all_anomalies


@flow(name="daily_ingestion", log_prints=True)
async def daily_ingestion_flow() -> dict:
    """Pipeline quotidien complet — point d'entrée Prefect."""
    log = get_run_logger()
    log.info("=== Daily ingestion start ===")

    # Scraping parallèle des deux sources
    brvm_task = scrape_brvm_task.submit()
    sika_task = scrape_sika_task.submit()

    brvm_prices: list[PriceData] = []
    sika_prices: list[PriceData] = []

    try:
        brvm_prices = await brvm_task.result()
    except Exception as exc:
        log.error(f"BRVM source totally failed: {exc}")

    try:
        sika_prices = await sika_task.result()
    except Exception as exc:
        log.error(f"Sika source totally failed: {exc}")

    # Validation et fusion
    final_prices = validate_task(brvm_prices, sika_prices)

    # Persistance
    upsert_result = await upsert_task(final_prices)

    # Détection anomalies
    anomalies = await detect_anomalies_task(final_prices)

    log.info("=== Daily ingestion done ===")
    return {
        "prices_persisted": upsert_result["inserted"],
        "anomalies_detected": len(anomalies),
        "brvm_count": len(brvm_prices),
        "sika_count": len(sika_prices),
    }


if __name__ == "__main__":
    asyncio.run(daily_ingestion_flow())
