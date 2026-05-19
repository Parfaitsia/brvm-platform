"""Persiste les prix BRVM scrapes en base de donnees."""
import asyncio
from app.core.database import db_session, close_db
from app.core.logging import configure_logging
from app.repositories.prices import PriceRepository
from app.scrapers.brvm import BRVMScraper
from app.scrapers.sika import SikaScraper
from app.services.cross_validation import cross_validate

configure_logging()


async def main() -> None:
    print("\n=== Etape 1 : scraping BRVM + Sika ===\n")

    # Scrape BRVM
    brvm_scraper = BRVMScraper(headless=True)
    brvm_prices = await brvm_scraper.fetch()
    print(f"BRVM scrape : {len(brvm_prices)} prix")

    # Scrape Sika
    sika_scraper = SikaScraper()
    try:
        sika_prices = await sika_scraper.fetch()
        print(f"Sika scrape : {len(sika_prices)} prix")
    except Exception as exc:
        print(f"Sika echec, on continue avec BRVM seul : {exc}")
        sika_prices = []

    # Validation croisee
    if sika_prices:
        print("\n=== Etape 2 : validation croisee ===\n")
        report = cross_validate(primary=brvm_prices, secondary=sika_prices)
        print(f"Tickers communs OK     : {len(report.matched_tickers)}")
        print(f"Tickers divergents     : {len(report.divergent_tickers)}")
        print(f"Tickers BRVM seulement : {len(report.only_in_primary)}")
        print(f"Tickers Sika seulement : {len(report.only_in_secondary)}")

        if report.divergent_tickers:
            print("\nDivergences detectees :")
            for ticker, diff in report.divergent_tickers[:5]:
                print(f"  - {ticker}: ecart {diff*100:.2f}%")

    # Persistance
    print("\n=== Etape 3 : persistance en DB ===\n")
    final_prices = brvm_prices  # source primaire
    async with db_session() as session:
        repo = PriceRepository(session)
        result = await repo.upsert_batch(final_prices)
        print(f"Resultat upsert : {result}")

    print("\nOK ! Verifier en DB avec :")
    print("  docker compose exec postgres psql -U brvm -d brvm "
          "-c \"SELECT COUNT(*) FROM prices;\"")

    await close_db()


if __name__ == "__main__":
    asyncio.run(main())