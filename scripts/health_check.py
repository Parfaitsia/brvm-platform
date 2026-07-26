"""Controle de sante du pipeline — a lancer chaque jour apres le scraping.

Detecte les pannes SILENCIEUSES : le cas ou la tache planifiee s'execute
fidelement mais ou rien n'arrive en base (Docker eteint, reseau coupe...).
C'est exactement ce qui a fait perdre 2 mois de donnees en mai-juillet 2026.

En cas de probleme, ecrit logs/HEALTH_ALERT.txt et sort en code 1.
Si tout va bien, supprime le fichier d'alerte s'il existait.

Usage :
    python scripts/health_check.py
"""

import asyncio
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy import text

from app.core.database import close_db, db_session
from app.core.logging import configure_logging

configure_logging()

ALERT_FILE = Path("logs/HEALTH_ALERT.txt")

# Seuils
MAX_DAYS_WITHOUT_DATA = 4      # week-end + 1 ferie tolere
MIN_COVERAGE_30D = 0.60        # au moins 60% des jours ouvres des 30 derniers jours
MIN_TICKERS_LAST_DAY = 30      # scraping partiel si moins
MAX_SIGNAL_LAG_DAYS = 4        # ecart tolere entre derniers prix et derniers signaux


def business_days_between(start: date, end: date) -> int:
    return sum(
        1
        for i in range((end - start).days + 1)
        if (start + timedelta(days=i)).weekday() < 5
    )


async def collect(session) -> dict:
    q = lambda sql: session.execute(text(sql))  # noqa: E731

    last_price_date = (await q("SELECT MAX(trade_date) FROM prices")).scalar()
    total_prices = (await q("SELECT COUNT(*) FROM prices")).scalar()

    tickers_last_day = (
        await q("""
            SELECT COUNT(*) FROM prices
            WHERE trade_date = (SELECT MAX(trade_date) FROM prices)
        """)
    ).scalar()

    days_30 = (
        await q("""
            SELECT COUNT(DISTINCT trade_date) FROM prices
            WHERE trade_date >= CURRENT_DATE - INTERVAL '30 days'
        """)
    ).scalar()

    last_ingest = (await q("SELECT MAX(ingested_at) FROM prices")).scalar()

    last_signal_date = (await q("SELECT MAX(as_of_date) FROM signals")).scalar()
    buy_signals = (
        await q("""
            SELECT COUNT(*) FROM signals
            WHERE as_of_date = (SELECT MAX(as_of_date) FROM signals)
              AND action = 'BUY'
        """)
    ).scalar()

    ohlc_errors = (
        await q("""
            SELECT COUNT(*) FROM prices
            WHERE high_price IS NOT NULL AND low_price IS NOT NULL
              AND (high_price < close_price OR low_price > close_price
                   OR high_price < low_price)
        """)
    ).scalar()

    bad_prices = (await q("SELECT COUNT(*) FROM prices WHERE close_price <= 0")).scalar()

    return {
        "last_price_date": last_price_date,
        "total_prices": total_prices,
        "tickers_last_day": tickers_last_day,
        "days_30": days_30,
        "last_ingest": last_ingest,
        "last_signal_date": last_signal_date,
        "buy_signals": buy_signals,
        "ohlc_errors": ohlc_errors,
        "bad_prices": bad_prices,
    }


def evaluate(d: dict) -> list[tuple[bool, str, str]]:
    """Retourne [(ok, libelle, detail), ...]."""
    today = date.today()
    checks: list[tuple[bool, str, str]] = []

    # 1. Fraicheur
    if d["last_price_date"] is None:
        checks.append((False, "Fraicheur des donnees", "AUCUNE donnee en base"))
    else:
        lag = (today - d["last_price_date"]).days
        checks.append((
            lag <= MAX_DAYS_WITHOUT_DATA,
            "Fraicheur des donnees",
            f"dernier prix le {d['last_price_date']} ({lag} jour(s))",
        ))

    # 2. Couverture 30 jours
    expected = business_days_between(today - timedelta(days=30), today)
    cov = d["days_30"] / expected if expected else 0
    checks.append((
        cov >= MIN_COVERAGE_30D,
        "Couverture 30 jours",
        f"{d['days_30']}/{expected} jours ouvres ({cov*100:.0f}%)",
    ))

    # 3. Completude du dernier scraping
    checks.append((
        (d["tickers_last_day"] or 0) >= MIN_TICKERS_LAST_DAY,
        "Completude du scraping",
        f"{d['tickers_last_day']} tickers a la derniere seance",
    ))

    # 4. Signaux a jour
    if d["last_signal_date"] is None:
        checks.append((False, "Signaux a jour", "aucun signal genere"))
    elif d["last_price_date"] is not None:
        lag = (d["last_price_date"] - d["last_signal_date"]).days
        checks.append((
            lag <= MAX_SIGNAL_LAG_DAYS,
            "Signaux a jour",
            f"derniers signaux le {d['last_signal_date']} "
            f"({d['buy_signals']} achats), retard {lag} jour(s)",
        ))

    # 5. Integrite
    checks.append((
        d["ohlc_errors"] == 0 and d["bad_prices"] == 0,
        "Integrite des donnees",
        f"{d['ohlc_errors']} OHLC incoherents, {d['bad_prices']} prix invalides",
    ))

    return checks


async def main() -> None:
    async with db_session() as session:
        data = await collect(session)
    await close_db()

    checks = evaluate(data)
    failed = [c for c in checks if not c[0]]

    print(f"\n{'='*64}")
    print(f"  CONTROLE DE SANTE — {datetime.now():%Y-%m-%d %H:%M}")
    print(f"{'='*64}")
    for ok, label, detail in checks:
        print(f"  [{'OK' if ok else 'KO'}] {label:<26} {detail}")
    print(f"  {'-'*60}")
    print(f"  Base : {data['total_prices']:,} prix au total")

    ALERT_FILE.parent.mkdir(exist_ok=True)

    if failed:
        lines = [
            f"ALERTE PIPELINE BRVM — {datetime.now():%Y-%m-%d %H:%M}",
            "",
            "Problemes detectes :",
        ]
        lines += [f"  - {label} : {detail}" for _, label, detail in failed]
        lines += [
            "",
            "Pistes :",
            "  1. Docker Desktop est-il lance ? (docker compose ps)",
            "  2. La machine a-t-elle acces a Internet ?",
            "  3. Consulter le dernier log : logs/daily_scraping_AAAA-MM-JJ.log",
            "  4. Relancer a la main : python scripts/run_daily_scraping.py",
            "",
            "Ce fichier disparaitra au prochain controle reussi.",
        ]
        ALERT_FILE.write_text("\n".join(lines), encoding="utf-8")
        print(f"\n  {len(failed)} probleme(s). Alerte ecrite : {ALERT_FILE}")
        sys.exit(1)

    if ALERT_FILE.exists():
        ALERT_FILE.unlink()
        print("\n  Tout est vert (alerte precedente levee).")
    else:
        print("\n  Tout est vert.")
    sys.exit(0)


if __name__ == "__main__":
    asyncio.run(main())
