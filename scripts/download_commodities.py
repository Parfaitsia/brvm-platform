"""Telecharge l'historique des matieres premieres depuis Sika.

Sika cote les commodities avec le meme format d'URL que les actions :
    /marches/download/{CODE}
Le telechargeur existant (SikaHistoryDownloader) fonctionne donc tel quel.

Cette premiere version ecrit en CSV, PAS en base : on inspecte la qualite
des donnees avant de decider du stockage et des features.

Usage :
    python scripts/download_commodities.py --start 2015-01 --end 2026-07
    python scripts/download_commodities.py --start 2026-01 --end 2026-07 --codes CACAO
"""

import argparse
import asyncio
import csv
from pathlib import Path

import httpx

from app.core.logging import configure_logging, get_logger
from app.scrapers.sika_history import SikaHistoryDownloader, _month_range

configure_logging()
logger = get_logger("commodities")

OUTPUT_DIR = Path("data/commodities")

# Matieres premieres liees a l'economie de l'UEMOA.
# Code Sika releve sur https://www.sikafinance.com/economie/commodities
COMMODITY_CODES: dict[str, str] = {
    "CACAO": "ABCCA",        # Cote d'Ivoire = 1er producteur mondial
    "CAOUTCHOUC": "ABCRU",   # SOGB, SAPH
    "PALM_OIL": "ABCPO",     # PALMCI
    "SUCRE": "ABCSB",        # SUCRIVOIRE
    "COTON": "ABCCT",        # FILTISAC, UNIWAX
    "CAFE": "ABCKC",         # exportations regionales
    "BRENT": "XBRUSD",       # TOTAL CI/SN, VIVO ENERGY
    "WTI": "ABCCL",          # reference petroliere alternative
    "OR": "XAUUSD",          # valeur refuge, exportations BF/Mali
}


async def download_one(
    downloader: SikaHistoryDownloader,
    client: httpx.AsyncClient,
    name: str,
    code: str,
    months: list[tuple],
) -> list[dict]:
    """Telecharge tous les mois d'une matiere premiere. Retourne les lignes."""
    downloader._client = client
    rows: list[dict] = []
    empty = 0

    for m_start, m_end in months:
        try:
            csv_text = await downloader._download_month(code, m_start, m_end)
            if not csv_text or len(csv_text.strip()) < 10:
                empty += 1
            else:
                # Le parser Sika attend un ticker ; on reutilise le nom lisible
                prices = downloader._parse_csv(csv_text, name[:10])
                for p in prices:
                    rows.append({
                        "commodity": name,
                        "code": code,
                        "date": p.trade_date.isoformat(),
                        "open": p.open_price,
                        "high": p.high_price,
                        "low": p.low_price,
                        "close": p.close_price,
                        "volume": p.volume,
                    })
        except Exception as exc:  # noqa: BLE001
            logger.error("month_failed", commodity=name,
                         month=m_start.strftime("%Y-%m"), error=str(exc)[:120])
        await asyncio.sleep(downloader.rate_limit)

    logger.info("commodity_done", commodity=name, rows=len(rows), empty_months=empty)
    return rows


async def main(args) -> None:
    codes = {
        n: c for n, c in COMMODITY_CODES.items()
        if not args.codes or n in {x.strip().upper() for x in args.codes.split(",")}
    }
    months = _month_range(args.start, args.end)
    total_req = len(codes) * len(months)

    print(f"\n{len(codes)} matiere(s) x {len(months)} mois = {total_req} requetes")
    print(f"Duree estimee : {total_req * args.rate_limit / 60:.0f} min\n")

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    downloader = SikaHistoryDownloader(rate_limit=args.rate_limit)

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "fr-FR,fr;q=0.9",
    }

    summary = []
    async with httpx.AsyncClient(
        timeout=45, follow_redirects=True, headers=headers
    ) as client:
        for name, code in codes.items():
            print(f"  {name} ({code})...", end="", flush=True)
            rows = await download_one(downloader, client, name, code, months)
            if rows:
                path = OUTPUT_DIR / f"{name}.csv"
                with path.open("w", newline="", encoding="utf-8") as f:
                    w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
                    w.writeheader()
                    w.writerows(rows)
                dates = [r["date"] for r in rows]
                summary.append((name, len(rows), min(dates), max(dates)))
                print(f" {len(rows)} lignes -> {path}")
            else:
                summary.append((name, 0, "—", "—"))
                print("  AUCUNE DONNEE")

    print(f"\n{'='*66}")
    print(f"  {'MATIERE':<14}{'LIGNES':>8}{'DEBUT':>14}{'FIN':>14}")
    print(f"  {'-'*62}")
    for name, n, d0, d1 in summary:
        print(f"  {name:<14}{n:>8}{d0:>14}{d1:>14}")
    print(f"\n  Fichiers dans {OUTPUT_DIR}/")
    print("  Inspecter la qualite avant integration en base.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", required=True, help="Mois debut (YYYY-MM)")
    parser.add_argument("--end", required=True, help="Mois fin (YYYY-MM)")
    parser.add_argument("--codes", help="Matieres a telecharger (defaut : toutes)")
    parser.add_argument("--rate-limit", type=float, default=2.5)
    args = parser.parse_args()
    asyncio.run(main(args))
