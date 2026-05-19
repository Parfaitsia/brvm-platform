"""Scraper Sika Finance — source de secours pour les prix BRVM.

URL : https://www.sikafinance.com/marches/aaz
Sika est un agrégateur fiable, utilisé comme fallback si BRVM officiel down.

ATTENTION : la colonne 0 contient le NOM COMPLET de la société,
pas le ticker. Le mapping NAME_TO_TICKER ci-dessous gère la conversion.
Les sociétés non listées sont skipées (sans bloquer).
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

SIKA_URL = "https://www.sikafinance.com/marches/aaz"
TABLE_SELECTOR = "table.tablesorter.tbl1"


# ============================================================================
# Mapping NOM_COMPLET → TICKER
# Source : référentiel BRVM 2026, à enrichir au fur et à mesure.
# Si une société manque ici, sa ligne sera skip par le parser Sika.
# ============================================================================
NAME_TO_TICKER: dict[str, str] = {
    "AFRICA GLOBAL LOGISTICS": "SDSC",
    "BANK OF AFRICA BENIN": "BOAB",
    "BANK OF AFRICA BURKINA FASO": "BOABF",
    "BANK OF AFRICA CI": "BOAC",
    "BANK OF AFRICA MALI": "BOAM",
    "BANK OF AFRICA NIGER": "BOAN",
    "BANK OF AFRICA SENEGAL": "BOAS",
    "BANQUE INTERNATIONALE POUR LE COMMERCE DU BENIN": "BICB",
    "BERNABE": "BNBC",
    "BICICI": "BICC",
    "CFAO CI": "CFAC",
    "CIE CI": "CIEC",
    "CORIS BANK INTERNATIONAL BF": "CBIBF",
    "CROWN SIEM": "CRSC",
    "ECOBANK CI": "ECOC",
    "ETI TG": "ETIT",
    "ERIUM": "ERIM",
    "FILTISAC CI": "FTSC",
    "LOTERIE NATIONALE DU BENIN": "LNBB",
    "MOVIS CI": "MOVI",
    "NEI CEDA CI": "NEIC",
    "NESTLE CI": "NTLC",
    "NSIA BANQUE": "NSBC",
    "ORAGROUP TOGO": "ORGT",
    "PALM COTE D'IVOIRE": "PALC",
    "TRACTAFRIC MOTORS COTE D'IVOIRE": "PRSC",
    "SAFCA COTE D'IVOIRE": "SAFC",
    "SUCRIVOIRE COTE D'IVOIRE": "SCRC",
    "SODE COTE D'IVOIRE": "SDCC",
    "EVIOSYS PACKAGING SIEM COTE D'IVOIRE": "SEMC",
    "SOCIETE GENERALE COTE D'IVOIRE": "SGBC",
    "VIVO ENERGY COTE D'IVOIRE": "SHEC",
    "SOCIETE IVOIRIENNE DE BANQUE COTE D'IVOIRE": "SIBC",
    "SICOR COTE D'IVOIRE": "SICC",
    "ERIUM COTE D'IVOIRE": "SIVC",
    "SOLIBRA COTE D'IVOIRE": "SLBC",
    "SMB COTE D'IVOIRE": "SMBC",
    "SONATEL SENEGAL": "SNTS",
    "SOGB COTE D'IVOIRE": "SOGC",
    "SAPH COTE D'IVOIRE": "SPHC",
    "SETAO COTE D'IVOIRE": "STAC",
    "SITAB COTE D'IVOIRE": "STBC",
    "TOTALENERGIES MARKETING COTE D'IVOIRE": "TTLC",
    "TOTALENERGIES MARKETING SENEGAL": "TTLS",
    "UNILEVER COTE D'IVOIRE": "UNLC",
    "UNIWAX COTE D'IVOIRE": "UNXC",
}


def _name_to_ticker(name: str) -> str | None:
    """Mapping nom complet société → ticker BRVM. None si inconnu."""
    cleaned = name.strip().upper()
    if cleaned in NAME_TO_TICKER:
        return NAME_TO_TICKER[cleaned]
    # Fallback : essayer sans espaces multiples
    normalized = " ".join(cleaned.split())
    return NAME_TO_TICKER.get(normalized)


def _parse_decimal(text: str) -> Decimal | None:
    """Parse un nombre formaté Sika."""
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
    """Parse un entier formaté Sika."""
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
        """Parse Sika — structure 2026.

        Colonnes : [0] Nom, [1] Ouverture, [2] +Haut, [3] +Bas,
                   [4] Volume titres, [5] Volume XOF, [6] Dernier, [7] Variation
        """
        soup = BeautifulSoup(html, "lxml")
        table = soup.select_one(TABLE_SELECTOR)
        if table is None:
            raise ParseError("Aucun tableau Sika trouvé")

        rows = table.select("tbody tr")
        if not rows:
            # Fallback : Sika met parfois les lignes directement dans <table>
            rows = table.find_all("tr")
            if not rows:
                raise ParseError("Aucune ligne dans le tableau Sika")

        items: list[PriceData] = []
        skipped = 0
        unmapped: list[str] = []

        for row in rows:
            cells = [c.get_text(strip=True) for c in row.find_all("td")]
            if len(cells) < 7:
                skipped += 1
                continue

            try:
                company_name = cells[0].strip().upper()
                ticker = _name_to_ticker(company_name)
                if ticker is None:
                    skipped += 1
                    if company_name and company_name not in unmapped:
                        unmapped.append(company_name)
                    continue

                open_price = _parse_decimal(cells[1])
                high_price = _parse_decimal(cells[2])
                low_price = _parse_decimal(cells[3])
                volume = _parse_int(cells[4]) or 0
                close_price = _parse_decimal(cells[6])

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
                    volume=volume,
                    source=DataSource.SIKA,
                    raw_payload={
                        "cells": cells,
                        "company_name": company_name,
                        "parsed_at": datetime.now(UTC).isoformat(),
                    },
                )
                items.append(price)
            except (ValueError, IndexError) as exc:
                skipped += 1
                self._log.debug("sika_row_skip", error=str(exc), cells=cells)
                continue

        self._log.info(
            "sika_parse_done",
            parsed=len(items),
            skipped=skipped,
            unmapped_count=len(unmapped),
        )
        if unmapped:
            self._log.warning("sika_unmapped_names", names=unmapped[:10])
        if not items:
            raise ParseError("Aucune ligne valide Sika")
        return items
