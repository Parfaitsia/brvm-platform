"""Scraper Sika Finance — source complementaire des prix BRVM.

URL : https://www.sikafinance.com/marches/aaz
Sika apporte le high/low que la page officielle BRVM ne publie pas.

ATTENTION : la premiere colonne contient le NOM COMPLET de la societe tel
que Sika l'affiche, pas le ticker. Le dictionnaire NAME_TO_TICKER assure la
correspondance. Les noms proviennent du tableau "BRVM : Les actions cotees"
de Sika ; ils different parfois de la denomination officielle BRVM, notamment
apres un changement de raison sociale :

    Sika "CROWN SIEM"  ->  BRVM "EVIOSYS PACKAGING SIEM"  ->  SEMC
    Sika "ERIUM"       ->  BRVM "ERIUM COTE D'IVOIRE"     ->  SIVC

Mapper ces noms vers de nouveaux tickers (CRSC, ERIM) creait des societes
fantomes recevant chaque jour la meme cotation que l'originale.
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
# La page contient DEUX tableaux : tbl1a pour les indices, tbl1 pour les
# actions. Sans le suffixe .tbl1 on recupere les indices.
TABLE_SELECTOR = "table.tablesorter.tbl1"


# ============================================================================
# Nom affiche par Sika -> ticker BRVM
# Releve sur le tableau "BRVM : Les actions cotees" et sur le menu deroulant
# du site. Les 48 valeurs de la cote y figurent.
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
    "CROWN SIEM": "SEMC",          # ex-Crown Siem, devenue Eviosys Packaging
    "ECOBANK CI": "ECOC",
    "ERIUM": "SIVC",               # ex-Sivom, renommee Erium
    "ETI TG": "ETIT",
    "FILTISAC CI": "FTSC",
    "LOTERIE NATIONALE DU BENIN": "LNBB",
    "MOVIS CI": "MOVI",
    "NEI CEDA CI": "NEIC",
    "NESTLE CI": "NTLC",
    "NSIA BANQUE": "NSBC",
    "ONATEL BF": "ONTBF",
    "ORAGROUP TOGO": "ORGT",
    "ORANGE CI": "ORAC",
    "PALMCI": "PALC",
    "SAFCA CI": "SAFC",
    "SAPH CI": "SPHC",
    "SERVAIR ABIDJAN CI": "ABJC",
    "SETAO CI": "STAC",
    "SGBCI": "SGBC",
    "SICABLE CI": "CABC",
    "SICOR": "SICC",
    "SITAB": "STBC",
    "SMB CI": "SMBC",
    "SOCIETE IVOIRIENNE DE BANQUE CI": "SIBC",
    "SODECI": "SDCC",
    "SOGB": "SOGC",
    "SOLIBRA CI": "SLBC",
    "SONATEL": "SNTS",
    "SUCRIVOIRE": "SCRC",
    "TOTAL CI": "TTLC",
    "TOTAL SENEGAL": "TTLS",
    "TRACTAFRIC MOTORS CI": "PRSC",
    "UNILEVER CI": "UNLC",
    "UNIWAX CI": "UNXC",
    "VIVO ENERGY CI": "SHEC",
}

# Variantes rencontrees : anciennes denominations ou libelles plus longs.
# Elles pointent vers le meme ticker que la forme courante.
NAME_ALIASES: dict[str, str] = {
    "EVIOSYS PACKAGING SIEM COTE D'IVOIRE": "SEMC",
    "EVIOSYS PACKAGING SIEM": "SEMC",
    "ERIUM COTE D'IVOIRE": "SIVC",
    "SIVOM COTE D'IVOIRE": "SIVC",
    "SONATEL SENEGAL": "SNTS",
    "SOCIETE GENERALE COTE D'IVOIRE": "SGBC",
    "VIVO ENERGY COTE D'IVOIRE": "SHEC",
    "TOTALENERGIES MARKETING COTE D'IVOIRE": "TTLC",
    "TOTALENERGIES MARKETING SENEGAL": "TTLS",
    "SUCRIVOIRE COTE D'IVOIRE": "SCRC",
    "PALM COTE D'IVOIRE": "PALC",
    "SODE COTE D'IVOIRE": "SDCC",
    "SOGB COTE D'IVOIRE": "SOGC",
    "SAPH COTE D'IVOIRE": "SPHC",
    "SETAO COTE D'IVOIRE": "STAC",
    "SITAB COTE D'IVOIRE": "STBC",
    "SMB COTE D'IVOIRE": "SMBC",
    "SICOR COTE D'IVOIRE": "SICC",
    "SOLIBRA COTE D'IVOIRE": "SLBC",
    "SAFCA COTE D'IVOIRE": "SAFC",
    "UNILEVER COTE D'IVOIRE": "UNLC",
    "UNIWAX COTE D'IVOIRE": "UNXC",
    "TRACTAFRIC MOTORS COTE D'IVOIRE": "PRSC",
    "SOCIETE IVOIRIENNE DE BANQUE COTE D'IVOIRE": "SIBC",
}

_ALL_NAMES: dict[str, str] = {**NAME_TO_TICKER, **NAME_ALIASES}


def _name_to_ticker(name: str) -> str | None:
    """Nom complet affiche par Sika -> ticker BRVM. None si inconnu."""
    normalized = " ".join(name.strip().upper().split())
    return _ALL_NAMES.get(normalized)


def _parse_decimal(text: str) -> Decimal | None:
    """Parse un nombre formate par Sika (espaces, virgule decimale)."""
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
    """Parse un entier formate par Sika."""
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
    """Scraper Sika Finance (HTTP simple, pas de JavaScript requis)."""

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
        """Parse le tableau des actions cotees.

        Colonnes : [0] Nom, [1] Ouverture, [2] +Haut, [3] +Bas,
                   [4] Volume titres, [5] Volume XOF, [6] Dernier, [7] Variation
        """
        soup = BeautifulSoup(html, "lxml")
        table = soup.select_one(TABLE_SELECTOR)
        if table is None:
            raise ParseError("Tableau des actions Sika introuvable")

        rows = table.select("tbody tr") or table.find_all("tr")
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

                items.append(
                    PriceData(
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
                )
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
            # Un nom inconnu signale soit une nouvelle cotation, soit un
            # changement de raison sociale : dans les deux cas il faut
            # completer NAME_TO_TICKER plutot que d'inventer un ticker.
            self._log.warning("sika_unmapped_names", names=unmapped[:10])
        if not items:
            raise ParseError("Aucune ligne valide Sika")
        return items