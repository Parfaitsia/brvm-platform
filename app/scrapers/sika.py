"""Scraper Sika Finance — source de secours pour les prix BRVM.

URL : https://www.sikafinance.com/marches/cotation_actions_brvm
Sika est un agrégateur fiable, utilisé comme fallback si BRVM officiel down.

Note : la structure peut changer. Comme BRVM, on isole les sélecteurs.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

import httpx
from bs4 import BeautifulSoup

from app.core.logging import get_logger
from app.schemas.ingestion import DataSource, PriceData
from app.scrapers.base import BaseScraper, ParseError, ScraperError, random_user_agent

logger = get_logger(__name__)

SIKA_URL = "https://www.sikafinance.com/marches/cotation_actions_brvm"

TABLE_SELECTOR = "table#tblCot, table.tablesorter, table"


def _parse_decimal(text: str) -> Decimal | None:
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


class SikaScraper(BaseScraper):
    """Scraper Sika Finance (HTTP simple, pas de JS requis)."""

    source = DataSource.SIKA

    def __init__(self, url: str = SIKA_URL) -> None:
        super().__init__(timeout_seconds=30)
        self.url = url

    async def fetch(self) -> list[PriceData]:
        html = await self._fetch_html()
        return self.parse(html, trade_date=date.today())

    async def _fetch_html(self) -> str:
        headers = {
            "User-Agent": random_user_agent(),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8",
        }
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout_seconds, follow_redirects=True
            ) as client:
                self._log.info("sika_fetch", url=self.url)
                response = await client.get(self.url, headers=headers)
                response.raise_for_status()
                return response.text
        except httpx.HTTPError as exc:
            raise ScraperError(f"HTTP Sika : {exc}") from exc

    def parse(self, html: str, trade_date: date) -> list[PriceData]:
        soup = BeautifulSoup(html, "lxml")
        # Cherche la 1ʳᵉ table contenant assez de lignes pour ressembler à une cotation
        candidate_tables = soup.find_all("table")
        table = None
        for t in candidate_tables:
            rows = t.find_all("tr")
            if len(rows) >= 10:  # cotation BRVM = 40+ lignes
                table = t
                break

        if table is None:
            raise ParseError("Aucun tableau de cotation Sika trouvé")

        rows = table.find_all("tr")
        items: list[PriceData] = []
        skipped = 0

        for row in rows:
            cells = [c.get_text(strip=True) for c in row.find_all("td")]
            if len(cells) < 4:
                skipped += 1
                continue

            try:
                # Sika layout typique : [Symbole, Cours veille, Cours, Variation%, Volume, ...]
                ticker_raw = cells[0].upper().strip()
                # Sika peut wrapper dans un lien : on extrait juste les lettres maj
                ticker = re.sub(r"[^A-Z0-9]", "", ticker_raw)[:10]
                if not ticker or len(ticker) < 2:
                    skipped += 1
                    continue

                previous_close = _parse_decimal(cells[1]) if len(cells) > 1 else None
                close_price = _parse_decimal(cells[2]) if len(cells) > 2 else None
                volume = _parse_int(cells[4]) if len(cells) > 4 else 0

                if close_price is None or close_price <= 0:
                    skipped += 1
                    continue

                price = PriceData(
                    ticker=ticker,
                    trade_date=trade_date,
                    close_price=close_price,
                    previous_close=previous_close,
                    volume=volume or 0,
                    source=DataSource.SIKA,
                    raw_payload={"cells": cells, "parsed_at": datetime.now(UTC).isoformat()},
                )
                items.append(price)
            except (ValueError, IndexError) as exc:
                skipped += 1
                self._log.debug("sika_row_skip", error=str(exc), cells=cells)
                continue

        self._log.info("sika_parse_done", parsed=len(items), skipped=skipped)
        if not items:
            raise ParseError("Aucune ligne valide Sika")
        return items
