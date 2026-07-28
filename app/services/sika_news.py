"""Collecteur d'actualites et de communiques Sika Finance.

Deux sources, deux structures :

1. /marches/actualites_bourse_brvm — flux d'actualites
   <li class="news-item">
     <a class="news-thumb"><img src="/i/info/s/BOAC.ci_<uuid>_s.jpg"></a>
     <div class="news-content">
       <a class="news-title">...</a>
       <div class="news-chapeau">...</div>
       <time class="news-date" datetime="2026-07-28T10:29:15">
   Le code de la societe est dans le nom de la vignette (rattachement
   fourni par la source). BRVMC0 = actualite de marche, sans societe.

2. /marches/communiques_brvm — tableau des publications officielles
   <td>24/07/2026</td>
   <td><a href="/docs/....pdf">SONATEL : SONATEL SN _ Rapport d'activites</a></td>
   Le nom de la societe precede le deux-points.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime

import httpx
from bs4 import BeautifulSoup

from app.core.logging import get_logger

logger = get_logger(__name__)

BASE = "https://www.sikafinance.com"
FEEDS: dict[str, str] = {
    "market": f"{BASE}/marches/actualites_bourse_brvm",
    "communiques": f"{BASE}/marches/communiques_brvm",
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "fr-FR,fr;q=0.9",
}

# Vignette : /i/info/<taille>/<CODE>_<uuid>_<taille>.jpg
IMG_CODE_RE = re.compile(r"/i/info/[a-z]/([A-Za-z0-9.]+?)_[0-9a-f]{8}-", re.I)
DATE_RE = re.compile(r"(\d{2})/(\d{2})/(\d{4})")

# ---------------------------------------------------------------------------
# Referentiel des noms tels qu'affiches par Sika (menu deroulant et
# communiques) vers les tickers BRVM.
# ---------------------------------------------------------------------------
DISPLAY_NAME_TO_TICKER: dict[str, str] = {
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
    "ERIUM": "ERIM",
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

# Code Sika (vignette) -> ticker BRVM
CODE_TO_TICKER: dict[str, str] = {
    "SDSC": "SDSC", "BOAB": "BOAB", "BOABF": "BOABF", "BOAC": "BOAC",
    "BOAM": "BOAM", "BOAN": "BOAN", "BOAS": "BOAS", "BICB": "BICB",
    "BNBC": "BNBC", "BICC": "BICC", "CFAC": "CFAC", "CIEC": "CIEC",
    "CBIBF": "CBIBF", "CRSC": "CRSC", "ECOC": "ECOC", "ERIM": "ERIM",
    "ETIT": "ETIT", "FTSC": "FTSC", "LNBB": "LNBB", "MOVI": "MOVI",
    "NEIC": "NEIC", "NTLC": "NTLC", "NSBC": "NSBC", "ONTBF": "ONTBF",
    "ORGT": "ORGT", "ORAC": "ORAC", "PALC": "PALC", "SAFC": "SAFC",
    "SPHC": "SPHC", "ABJC": "ABJC", "STAC": "STAC", "SGBC": "SGBC",
    "CABC": "CABC", "SICC": "SICC", "STBC": "STBC", "SMBC": "SMBC",
    "SIBC": "SIBC", "SDCC": "SDCC", "SOGC": "SOGC", "SLBC": "SLBC",
    "SNTS": "SNTS", "SCRC": "SCRC", "TTLC": "TTLC", "TTLS": "TTLS",
    "PRSC": "PRSC", "UNLC": "UNLC", "UNXC": "UNXC", "SHEC": "SHEC",
    "SEMC": "SEMC", "SIVC": "SIVC",
}


@dataclass
class NewsItem:
    url: str
    title: str
    summary: str | None
    published_at: datetime
    ticker: str | None
    feed: str

    @property
    def url_hash(self) -> str:
        return hashlib.sha256(self.url.encode("utf-8")).hexdigest()


def _norm(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip().upper())


def ticker_from_image(src: str | None) -> str | None:
    """Ticker deduit du nom de la vignette d'un article."""
    if not src:
        return None
    m = IMG_CODE_RE.search(src)
    if not m:
        return None
    # BOAC.ci -> BOAC ; BRVMC0 -> indice, pas une societe
    code = m.group(1).split(".")[0].upper()
    return CODE_TO_TICKER.get(code)


def ticker_from_title(title: str) -> str | None:
    """Ticker deduit du prefixe d'un communique.

    Format : "SONATEL : SONATEL SN _ Rapport d'activites - 1er semestre 2026"
    """
    if ":" not in title:
        return None
    prefix = _norm(title.split(":", 1)[0])
    return DISPLAY_NAME_TO_TICKER.get(prefix)


# ---------------------------------------------------------------------------
# Parsers
# ---------------------------------------------------------------------------
def parse_market_feed(html: str) -> list[NewsItem]:
    """Flux d'actualites : liste de <li class="news-item">."""
    soup = BeautifulSoup(html, "lxml")
    items: list[NewsItem] = []

    for li in soup.select("li.news-item"):
        title_el = li.select_one("a.news-title")
        time_el = li.select_one("time.news-date")
        if title_el is None or time_el is None:
            continue

        href = title_el.get("href", "")
        if not href:
            continue
        url = href if href.startswith("http") else BASE + href

        # L'attribut datetime est en ISO : plus fiable que le texte affiche
        published: datetime | None = None
        iso = time_el.get("datetime")
        if iso:
            try:
                published = datetime.fromisoformat(iso)
            except ValueError:
                published = None
        if published is None:
            m = DATE_RE.search(time_el.get_text())
            if not m:
                continue
            d, mo, y = m.groups()
            published = datetime(int(y), int(mo), int(d))

        # L'image est dans a.news-thumb, element FRERE de div.news-content :
        # on la cherche donc au niveau du <li>, pas depuis le titre.
        img = li.select_one("a.news-thumb img")
        ticker = ticker_from_image(img.get("src") if img else None)

        chapeau = li.select_one("div.news-chapeau")
        summary = None
        if chapeau:
            summary = re.sub(r"\s+", " ", chapeau.get_text(" ", strip=True))[:600] or None

        items.append(NewsItem(
            url=url,
            title=re.sub(r"\s+", " ", title_el.get_text(strip=True)),
            summary=summary,
            published_at=published,
            ticker=ticker,
            feed="market",
        ))
    return items


def parse_communiques(html: str) -> list[NewsItem]:
    """Communiques officiels : tableau date / lien PDF."""
    soup = BeautifulSoup(html, "lxml")
    items: list[NewsItem] = []

    for row in soup.select("table.tablesorter tbody tr"):
        cells = row.find_all("td")
        if len(cells) < 2:
            continue

        m = DATE_RE.search(cells[0].get_text(strip=True))
        if not m:
            continue
        d, mo, y = m.groups()
        try:
            published = datetime(int(y), int(mo), int(d))
        except ValueError:
            continue

        link = cells[1].find("a", href=True)
        if link is None:
            continue
        href = link["href"]
        url = href if href.startswith("http") else BASE + href
        title = re.sub(r"\s+", " ", link.get_text(strip=True))

        items.append(NewsItem(
            url=url,
            title=title,
            summary=None,
            published_at=published,
            ticker=ticker_from_title(title),
            feed="communiques",
        ))
    return items


def parse_feed(html: str, feed: str) -> list[NewsItem]:
    return parse_market_feed(html) if feed == "market" else parse_communiques(html)


# ---------------------------------------------------------------------------
async def fetch_feed(client: httpx.AsyncClient, feed: str) -> list[NewsItem]:
    r = await client.get(FEEDS[feed], timeout=30)
    r.raise_for_status()
    items = parse_feed(r.text, feed)
    logger.info("news_feed_parsed", feed=feed, articles=len(items),
                with_ticker=sum(1 for i in items if i.ticker))
    return items


async def fetch_all() -> list[NewsItem]:
    out: list[NewsItem] = []
    async with httpx.AsyncClient(headers=HEADERS, follow_redirects=True) as client:
        for feed in FEEDS:
            try:
                out.extend(await fetch_feed(client, feed))
            except Exception as exc:  # noqa: BLE001
                logger.error("news_feed_failed", feed=feed, error=str(exc)[:200])
    return out