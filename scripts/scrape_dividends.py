"""Scrape les dividendes historiques depuis les fiches societes Sika.

Chaque page cotation_{CODE} contient un tableau "DERNIERS DIVIDENDES"
(5 dernieres annees : Annee | Montant | Rendement).

L'ex-date exacte n'etant pas fournie, on l'approxime au 31 mai de
l'annee fiscale + 1 (standard BRVM : AG avril, paiement mai-juin).
L'approximation est tracee dans le champ notes.

Usage :
    python scripts/scrape_dividends.py
"""

import asyncio
import re
from datetime import date
from decimal import Decimal

import httpx
from bs4 import BeautifulSoup
from sqlalchemy import text

from app.core.database import close_db, db_session
from app.core.logging import configure_logging, get_logger
from app.scrapers.sika_history import SIKA_CODES

configure_logging()
logger = get_logger("scrape_dividends")

COTATION_URL = "https://www.sikafinance.com/marches/cotation_{code}"
RATE_LIMIT = 2.0

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "fr-FR,fr;q=0.9",
}

YEAR_RE = re.compile(r"^(19|20)\d{2}$")


def _parse_amount(txt: str) -> Decimal | None:
    cleaned = txt.replace("\xa0", "").replace(" ", "").replace(",", ".").strip()
    cleaned = re.sub(r"[^\d.]", "", cleaned)
    if not cleaned:
        return None
    try:
        v = Decimal(cleaned)
        return v if v > 0 else None
    except Exception:
        return None


def parse_dividends(html: str) -> list[tuple[int, Decimal]]:
    """Extrait [(fiscal_year, amount), ...] du tableau DERNIERS DIVIDENDES.

    Strategie robuste : parcourt toutes les tables, retient les lignes
    dont la 1re cellule est une annee (20xx) et la 2e un montant > 0.
    """
    soup = BeautifulSoup(html, "lxml")
    results: list[tuple[int, Decimal]] = []

    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        candidates: list[tuple[int, Decimal]] = []
        for tr in rows:
            cells = [c.get_text(strip=True) for c in tr.find_all("td")]
            if len(cells) < 2:
                continue
            if not YEAR_RE.match(cells[0]):
                continue
            amount = _parse_amount(cells[1])
            if amount is None:
                continue
            candidates.append((int(cells[0]), amount))
        # La table dividendes a typiquement 3-5 lignes annee/montant
        if len(candidates) >= 2:
            results = candidates
            break

    return results


async def fetch_dividends(client: httpx.AsyncClient, code: str) -> list[tuple[int, Decimal]]:
    url = COTATION_URL.format(code=code)
    r = await client.get(url, timeout=30)
    r.raise_for_status()
    return parse_dividends(r.text)


async def save_dividends(ticker: str, dividends: list[tuple[int, Decimal]]) -> int:
    """Upsert dans la table dividends. Retourne le nb de lignes traitees."""
    saved = 0
    async with db_session() as session:
        # Resoudre company_id
        row = (
            await session.execute(
                text("SELECT id FROM companies WHERE ticker = :t"),
                {"t": ticker},
            )
        ).first()
        if row is None:
            logger.warning("company_not_found", ticker=ticker)
            return 0
        company_id = row[0]

        for fiscal_year, amount in dividends:
            # Ex-date approximee : 31 mai de l'annee suivante
            ex_date = date(fiscal_year + 1, 5, 31)
            await session.execute(
                text("""
                    INSERT INTO dividends
                        (company_id, ex_dividend_date, amount_per_share,
                         fiscal_year, source, notes)
                    VALUES
                        (:cid, :exd, :amt, :fy, 'SIKA',
                         'ex-date approximee (31 mai N+1), montant net Sika')
                    ON CONFLICT (company_id, ex_dividend_date, dividend_type)
                    DO UPDATE SET
                        amount_per_share = EXCLUDED.amount_per_share,
                        fiscal_year = EXCLUDED.fiscal_year
                """),
                {"cid": company_id, "exd": ex_date, "amt": amount, "fy": fiscal_year},
            )
            saved += 1
    return saved


async def main() -> None:
    print(f"\nScraping des dividendes pour {len(SIKA_CODES)} societes...\n")
    total = 0
    empty: list[str] = []
    errors: list[str] = []

    async with httpx.AsyncClient(headers=HEADERS, follow_redirects=True) as client:
        for ticker, code in SIKA_CODES.items():
            try:
                divs = await fetch_dividends(client, code)
                if divs:
                    n = await save_dividends(ticker, divs)
                    total += n
                    years = ", ".join(f"{y}:{a}" for y, a in divs)
                    print(f"  [OK] {ticker:6s} : {n} dividendes ({years})")
                else:
                    empty.append(ticker)
                    print(f"  [--] {ticker:6s} : aucun dividende trouve")
            except Exception as exc:  # noqa: BLE001
                errors.append(ticker)
                print(f"  [KO] {ticker:6s} : {type(exc).__name__}: {str(exc)[:80]}")
            await asyncio.sleep(RATE_LIMIT)

    print(f"\n=== RESULTAT ===")
    print(f"  Dividendes enregistres : {total}")
    print(f"  Societes sans dividende trouve : {len(empty)} {empty[:10]}")
    print(f"  Erreurs : {len(errors)} {errors[:10]}")
    print("\nVerification :")
    print('  docker compose exec postgres psql -U brvm -d brvm -c '
          '"SELECT c.ticker, d.fiscal_year, d.amount_per_share FROM dividends d '
          'JOIN companies c ON c.id=d.company_id ORDER BY c.ticker, d.fiscal_year;"')

    await close_db()


if __name__ == "__main__":
    asyncio.run(main())
