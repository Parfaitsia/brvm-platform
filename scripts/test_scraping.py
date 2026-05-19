"""Test interactif des scrapers BRVM en live."""
import asyncio
from app.core.logging import configure_logging
from app.scrapers.brvm import BRVMScraper
from app.scrapers.sika import SikaScraper

configure_logging()


async def test_brvm() -> None:
    print("\n=== Test scraping BRVM officiel ===")
    print("Lancement Playwright (Chromium headless)... 30-60s\n")

    scraper = BRVMScraper(headless=True)
    try:
        prices = await scraper.fetch()
        print(f"\n[OK] {len(prices)} prix recuperes\n")
        print(f"{'TICKER':<10} {'CLOSE':>12} {'VOLUME':>12} {'PREV':>12}")
        print("-" * 50)
        for p in prices[:15]:
            prev = str(p.previous_close) if p.previous_close else "-"
            print(f"{p.ticker:<10} {str(p.close_price):>12} {p.volume:>12} {prev:>12}")
        if len(prices) > 15:
            print(f"... et {len(prices) - 15} autres")
        return prices
    except Exception as exc:
        print(f"\n[KO BRVM] {type(exc).__name__}: {exc}")
        return []


async def test_sika() -> None:
    print("\n\n=== Test scraping Sika Finance ===")
    scraper = SikaScraper()
    try:
        prices = await scraper.fetch()
        print(f"\n[OK] {len(prices)} prix recuperes\n")
        for p in prices[:10]:
            print(f"  {p.ticker:<10} close={p.close_price}  volume={p.volume}")
        return prices
    except Exception as exc:
        print(f"\n[KO Sika] {type(exc).__name__}: {exc}")
        return []


async def main() -> None:
    brvm = await test_brvm()
    sika = await test_sika()
    print("\n\n=== Resume ===")
    print(f"BRVM: {len(brvm)} tickers")
    print(f"Sika: {len(sika)} tickers")


if __name__ == "__main__":
    asyncio.run(main())