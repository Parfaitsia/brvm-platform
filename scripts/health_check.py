"""Controle de sante du pipeline — a lancer chaque jour apres le scraping.

Detecte les pannes SILENCIEUSES : le cas ou la tache planifiee s'execute
fidelement mais ou rien n'arrive en base (Docker eteint, reseau coupe...).
C'est exactement ce qui a fait perdre 2 mois de donnees en mai-juillet 2026.

En cas de probleme, ecrit logs/HEALTH_ALERT.txt et sort en code 1.
Si tout va bien, supprime le fichier d'alerte s'il existait.

Usage :
    python scripts/health_check.py
"""

import argparse
import asyncio
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy import text

from app.core.database import close_db, db_session
from app.core.logging import configure_logging
from app.services.notify import is_configured, send_alert

configure_logging()

ALERT_FILE = Path("logs/HEALTH_ALERT.txt")
# Trace du dernier courriel envoye : evite de notifier le meme incident
# tous les jours tant qu'il n'est pas resolu.
NOTIFIED_FILE = Path("logs/.last_alert_sent")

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
    # La base peut etre injoignable : Docker eteint, conteneur arrete,
    # disque plein. C'est justement le cas ou l'alerte est la plus utile,
    # or une exception non rattrapee interromprait le script avant tout
    # controle et aucun courriel ne partirait.
    data = None
    db_error = None
    try:
        async with db_session() as session:
            data = await collect(session)
        await close_db()
    except Exception as exc:  # noqa: BLE001
        db_error = f"{type(exc).__name__}: {str(exc)[:200]}"

    if db_error is not None:
        checks = [(False, "Connexion a la base", "base injoignable")]
        data = {"total_prices": 0}
    else:
        checks = evaluate(data)

    failed = [c for c in checks if not c[0]]

    print(f"\n{'='*64}")
    print(f"  CONTROLE DE SANTE — {datetime.now():%Y-%m-%d %H:%M}")
    print(f"{'='*64}")
    for ok, label, detail in checks:
        print(f"  [{'OK' if ok else 'KO'}] {label:<26} {detail}")
    print(f"  {'-'*60}")
    if db_error is None:
        print(f"  Base : {data['total_prices']:,} prix au total")
    else:
        print(f"  Base injoignable : {db_error}")

    ALERT_FILE.parent.mkdir(exist_ok=True)

    if failed:
        lines = [
            f"ALERTE PIPELINE BRVM — {datetime.now():%Y-%m-%d %H:%M}",
            "",
            "Problemes detectes :",
        ]
        lines += [f"  - {label} : {detail}" for _, label, detail in failed]
        if db_error is not None:
            lines += [
                "",
                f"Erreur technique : {db_error}",
                "",
                "Pistes :",
                "  1. Docker Desktop est-il lance ?",
                "  2. Les conteneurs tournent-ils ? (docker compose ps)",
                "  3. Les redemarrer : docker compose up -d postgres redis",
                "",
                "Aucun autre controle n'a pu etre effectue : sans base de",
                "donnees, l'etat du pipeline est inconnu.",
            ]
        else:
            lines += [
                "",
                "Pistes :",
                "  1. Docker Desktop est-il lance ? (docker compose ps)",
                "  2. La machine a-t-elle acces a Internet ?",
                "  3. Consulter le dernier log : logs/daily_scraping_AAAA-MM-JJ.log",
                "  4. Relancer a la main : python scripts/run_daily_scraping.py",
            ]
        lines += [
            "",
            "Ce fichier disparaitra au prochain controle reussi.",
        ]
        body = "\n".join(lines)
        ALERT_FILE.write_text(body, encoding="utf-8")
        print(f"\n  {len(failed)} probleme(s). Alerte ecrite : {ALERT_FILE}")

        # Empreinte de l'incident : on ne renvoie un courriel que si les
        # problemes ont change. Sinon une panne de trois jours declencherait
        # trois courriels identiques, et on finirait par les ignorer.
        fingerprint = "|".join(sorted(label for _, label, _ in failed))
        already = (
            NOTIFIED_FILE.read_text(encoding="utf-8").strip()
            if NOTIFIED_FILE.exists() else ""
        )

        if not is_configured():
            print(f"  Alerte par courriel non configuree "
                  f"(voir docs/CONFIG_ALERT.md).")
        elif fingerprint == already:
            print(f"  Courriel deja envoye pour cet incident, "
                  f"pas de nouvel envoi.")
        else:
            subject = (
                f"{len(failed)} probleme(s) sur le pipeline "
                f"— {datetime.now():%d/%m}"
            )
            if send_alert(subject, body):
                NOTIFIED_FILE.write_text(fingerprint, encoding="utf-8")
                print(f"  Alerte envoyee par courriel.")
            else:
                print(f"  Echec de l'envoi du courriel (voir les logs).")
        sys.exit(1)

    # --- Tout est vert ---
    if ALERT_FILE.exists():
        ALERT_FILE.unlink()
        print("\n  Tout est vert (alerte precedente levee).")
        # Signaler le retablissement : sans cela, on ne saurait pas quand
        # le probleme s'est resolu.
        if NOTIFIED_FILE.exists():
            NOTIFIED_FILE.unlink()
            if is_configured():
                send_alert(
                    f"Pipeline retabli — {datetime.now():%d/%m}",
                    f"Le controle de sante du "
                    f"{datetime.now():%Y-%m-%d %H:%M} est entierement vert.\n\n"
                    f"Base : {data.get('total_prices', 0):,} prix au total.\n"
                    f"Derniere seance : {data.get('last_trade_date', '?')}.",
                )
    else:
        print("\n  Tout est vert.")
    sys.exit(0)


def test_alert() -> None:
    """Envoie un courriel de controle pour verifier la configuration."""
    if not is_configured():
        print("\n  Alerte non configuree. Renseigner dans .env :")
        print("    ALERT_EMAIL_TO, ALERT_SMTP_USER, ALERT_SMTP_PASSWORD")
        print("  Voir docs/CONFIG_ALERT.md")
        sys.exit(1)
    ok = send_alert(
        f"Test de configuration — {datetime.now():%d/%m %H:%M}",
        "Ceci est un courriel de controle.\n\n"
        "Si tu le recois, les alertes du pipeline BRVM sont operationnelles.\n"
        "Tu seras prevenu quand le controle de sante detectera un probleme :\n"
        "  - donnees non mises a jour depuis plus de 4 jours\n"
        "  - couverture insuffisante des seances\n"
        "  - signaux en retard\n"
        "  - incoherences dans les prix\n",
    )
    print("\n  Courriel envoye." if ok
          else "\n  Echec de l'envoi (voir les logs).")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--test-alert", action="store_true",
                        help="Envoyer un courriel de controle")
    args = parser.parse_args()
    if args.test_alert:
        test_alert()
    else:
        asyncio.run(main())