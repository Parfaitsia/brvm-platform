"""Scraper BRVM officiel — prix de clôture journaliers.

URL cible : https://www.brvm.org/fr/cours-actions/0
Stratégie :
- Playwright headless (la page utilise JS pour charger le tableau)
- Parse via BeautifulSoup une fois le DOM chargé
- Validation Pydantic stricte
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

# Sélecteur DOM — structure BRVM 2026
TABLE_SELECTOR = "div.table-responsive table.table.table-hover.table-striped"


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
            from playwright.async_api import async_playwright  # type: ignore[import-not-found]
        except ImportError as exc:
            raise ScraperError(
                "Playwright non installé. Installer avec : pip install playwright "
                "&& playwright install chromium"
            ) from exc

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=self.headless)
            context = await browser.new_context(user_agent=random_user_agent())
            page = await context.new_page()

            try:
                self._log.info("brvm_navigate", url=self.url)
                await page.goto(self.url, timeout=DEFAULT_TIMEOUT_MS, wait_until="networkidle")
                await page.wait_for_selector(TABLE_SELECTOR, timeout=DEFAULT_TIMEOUT_MS)
                # Petit délai pour finalisation du JS / pagination
                await asyncio.sleep(1.5)
                html = await page.content()
                return html
            except Exception as exc:
                raise ScraperError(f"Échec navigation BRVM : {exc}") from exc
            finally:
                await context.close()
                await browser.close()

    def parse(self, html: str, trade_date: date) -> list[PriceData]:
        """Parse le HTML BRVM — méthode séparée pour faciliter les tests."""
        soup = BeautifulSoup(html, "lxml")
        table = soup.select_one(TABLE_SELECTOR)
        if table is None:
            raise ParseError("Tableau de cotation introuvable dans la page BRVM")

        rows = table.select("tbody tr")
        if not rows:
            raise ParseError("Aucune ligne dans le tableau BRVM")

        items: list[PriceData] = []
        skipped = 0

        for row in rows:
            cells = [c.get_text(strip=True) for c in row.find_all("td")]
            if len(cells) < 6:
                skipped += 1
                continue

            try:
                # Structure BRVM 2026 :
                # [0] Symbole, [1] Nom complet, [2] Volume,
                # [3] Cours veille, [4] Cours ouverture, [5] Cours cloture,
                # [6] Variation %
                ticker = cells[0].upper().strip()
                if not ticker or len(ticker) > 10 or not ticker.isalnum():
                    skipped += 1
                    continue

                volume = _parse_int(cells[2]) or 0
                previous_close = _parse_decimal(cells[3])
                open_price = _parse_decimal(cells[4])
                close_price = _parse_decimal(cells[5])

                if close_price is None or close_price <= 0:
                    skipped += 1
                    continue

                price = PriceData(
                    ticker=ticker,
                    trade_date=trade_date,
                    open_price=open_price,
                    high_price=None,   # non fourni par BRVM dans cette vue
                    low_price=None,
                    close_price=close_price,
                    previous_close=previous_close,
                    volume=volume,
                    source=DataSource.BRVM,
                    raw_payload={
                        "cells": cells,
                        "parsed_at": datetime.now(UTC).isoformat(),
                    },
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
