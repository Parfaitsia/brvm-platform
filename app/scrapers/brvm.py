"""Scraper BRVM officiel — prix de clôture journaliers.

URL cible : https://www.brvm.org/fr/cours-actions/0
Stratégie :
- Playwright headless (la page utilise JS pour charger le tableau)
- Parse via BeautifulSoup une fois le DOM chargé
- Validation Pydantic stricte

⚠️ La structure HTML de BRVM peut changer : ce scraper expose des constantes
qu'on pourra ajuster sans toucher à la logique. Si BRVM bloque, on bascule
sur SikaScraper (cf. validator croisé).
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

from bs4 import BeautifulSoup

from app.core.logging import get_logger
from app.schemas.ingestion import DataSource, PriceData
from app.scrapers.base import BaseScraper, ParseError, ScraperError, random_user_agent

logger = get_logger(__name__)

BRVM_PRICES_URL = "https://www.brvm.org/fr/cours-actions/0"
DEFAULT_TIMEOUT_MS = 30_000

# Sélecteurs DOM — à ajuster si BRVM change sa page
TABLE_SELECTOR = "table.cours_actions_jour, table#datatable, table.views-table"
ROW_SELECTOR = "tbody tr"


def _parse_decimal(text: str) -> Decimal | None:
    """Parse un nombre formaté BRVM (espaces, virgule décimale)."""
    if not text or text.strip() in ("-", "—", "N/A", ""):
        return None
    cleaned = text.replace("\xa0", "").replace(" ", "").replace(",", ".").strip()
    cleaned = re.sub(r"[^\d.\-]", "", cleaned)
    if not cleaned:
        return None
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def _parse_int(text: str) -> int | None:
    """Parse un entier formaté BRVM (espaces comme séparateur)."""
    if not text:
        return None
    cleaned = text.replace("\xa0", "").replace(" ", "").strip()
    cleaned = re.sub(r"[^\d\-]", "", cleaned)
    if not cleaned:
        return None
    try:
        return int(cleaned)
    except ValueError:
        return None


class BRVMScraper(BaseScraper):
    """Scraper officiel BRVM via Playwright."""

    source = DataSource.BRVM

    def __init__(self, url: str = BRVM_PRICES_URL, headless: bool = True) -> None:
        super().__init__(timeout_seconds=60)
        self.url = url
        self.headless = headless

    async def fetch(self) -> list[PriceData]:
        """Récupère les prix du jour."""
        html = await self._fetch_html()
        trade_date = date.today()
        return self.parse(html, trade_date=trade_date)

    async def _fetch_html(self) -> str:
        """Lance Playwright et récupère le HTML rendu."""
        try:
            # Import à la volée : Playwright n'est pas obligatoire pour le worker minimal
            from playwright.async_api import async_playwright  # type: ignore[import-not-found]
        except ImportError as exc:
            raise ScraperError(
                "Playwright non installé. Installer avec : pip install playwright && playwright install chromium"
            ) from exc

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=self.headless)
            context = await browser.new_context(user_agent=random_user_agent())
            page = await context.new_page()

            try:
                self._log.info("brvm_navigate", url=self.url)
                await page.goto(self.url, timeout=DEFAULT_TIMEOUT_MS, wait_until="networkidle")
                # Attente explicite du tableau
                await page.wait_for_selector(TABLE_SELECTOR, timeout=DEFAULT_TIMEOUT_MS)
                # Petit délai pour finalisation du JS
                await asyncio.sleep(1.0)
                html = await page.content()
                return html
            except Exception as exc:
                raise ScraperError(f"Échec navigation BRVM : {exc}") from exc
            finally:
                await context.close()
                await browser.close()

    def parse(self, html: str, trade_date: date) -> list[PriceData]:
        """Parse le HTML — méthode séparée pour faciliter les tests avec fixtures."""
        soup = BeautifulSoup(html, "lxml")
        table = soup.select_one(TABLE_SELECTOR)
        if table is None:
            raise ParseError("Tableau de cotation introuvable dans la page BRVM")

        rows = table.select(ROW_SELECTOR)
        if not rows:
            raise ParseError("Aucune ligne dans le tableau BRVM")

        items: list[PriceData] = []
        skipped = 0

        for row in rows:
            cells = [c.get_text(strip=True) for c in row.find_all("td")]
            if len(cells) < 5:
                skipped += 1
                continue

            try:
                # Schéma BRVM typique :
                # [Symbole, Volume, Cours veille, Cours ouverture, Cours plus haut,
                #  Cours plus bas, Cours clôture, Variation %]
                # On reste robuste aux variations en cherchant par position défensive.
                ticker = cells[0].upper().strip()
                if not ticker or len(ticker) > 10:
                    skipped += 1
                    continue

                volume = _parse_int(cells[1]) or 0
                previous_close = _parse_decimal(cells[2]) if len(cells) > 2 else None
                open_price = _parse_decimal(cells[3]) if len(cells) > 3 else None
                high_price = _parse_decimal(cells[4]) if len(cells) > 4 else None
                low_price = _parse_decimal(cells[5]) if len(cells) > 5 else None
                close_price = _parse_decimal(cells[6]) if len(cells) > 6 else None

                if close_price is None or close_price <= 0:
                    skipped += 1
                    continue

                price = PriceData(
                    ticker=ticker,
                    trade_date=trade_date,
                    open_price=open_price,
                    high_price=high_price,
                    low_price=low_price,
                    close_price=close_price,
                    previous_close=previous_close,
                    volume=volume,
                    source=DataSource.BRVM,
                    raw_payload={"cells": cells, "parsed_at": datetime.now(UTC).isoformat()},
                )
                items.append(price)
            except (ValueError, IndexError, KeyError) as exc:
                skipped += 1
                self._log.debug("brvm_row_skip", error=str(exc), cells=cells)
                continue

        self._log.info("brvm_parse_done", parsed=len(items), skipped=skipped)
        if not items:
            raise ParseError("Aucune ligne valide extraite du tableau BRVM")
        return items
