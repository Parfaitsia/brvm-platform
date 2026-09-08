"""Scraping quotidien — lance par la tache planifiee Windows.

1. Verifie que le jour est ouvre (BRVM fermee samedi/dimanche)
2. Scrape BRVM (primaire) + Sika (secondaire)
3. Validation croisee
4. Fusion : close/volume BRVM enrichis du high/low Sika
5. Persistance idempotente
6. Detection d'anomalies

Sortie : code 0 si prix persistes OU si jour non ouvre, 1 en cas d'echec.
"""

import argparse
import asyncio
import sys
from datetime import UTC, date, datetime

from sqlalchemy import text

from app.core.database import close_db, db_session
from app.core.logging import configure_logging, get_logger
from app.repositories.prices import PriceRepository
from app.scrapers.brvm import BRVMScraper
from app.scrapers.sika import SikaScraper
from app.services.cross_validation import cross_validate
from app.services.price_merge import merge_prices

configure_logging()
logger = get_logger("daily_scraping")


class NoDataAvailable(RuntimeError):
    """Aucune source n'a pu fournir de prix (reseau coupe, sites down...)."""


class MarketClosed(RuntimeError):
    """Jour non ouvre : la BRVM ne cote pas."""


class SessionNotPublished(RuntimeError):
    """Seance pas encore cotee : le site affiche l'etat d'avant ouverture."""


class SessionDuplicate(RuntimeError):
    """Seance identique a la precedente : jour ferie ou marche ferme."""


# Horaires BRVM (source : brvm.org) : pre-ouverture 09h00, seance continue
# 09h30-15h00, cours de cloture publie a 15h00 avec un differe de 15 min.
# Avant cloture, le site affiche les cours de reference de la veille avec
# des volumes nuls. Enregistrer cet etat creerait une seance fantome qui
# duplique la cloture precedente et fausse tous les indicateurs. On exige
# donc qu'une part minimale des titres ait reellement echange.
MIN_TRADED_RATIO = 0.20

# Un jour ferie, Sika continue d'afficher les cours de la derniere seance
# cotee, volumes compris. Le controle MIN_TRADED_RATIO ne le detecte pas :
# les volumes sont bien reels, ils datent simplement de la veille.
#
# Cas vecu le 7 aout 2026, fete de l'independance ivoirienne : le 6 et le 7
# ont ete enregistres avec exactement le meme volume total (594 933).
#
# On compare donc la seance a la precedente : si presque tous les titres
# ont le meme cours ET le meme volume, ce n'est pas une nouvelle seance.
MAX_IDENTICAL_RATIO = 0.95


async def run(force: bool = False) -> int:
    """Retourne le nombre de prix persistes."""
    started = datetime.now(UTC)
    today = date.today()

    # --- 0. Garde-fou jour ouvre ---
    # Sans ce controle, un scraping du week-end enregistre les prix de
    # vendredi sous la date de samedi/dimanche : cela cree des seances
    # fantomes qui faussent les indicateurs techniques et les labels ML.
    if today.weekday() >= 5 and not force:
        logger.info("market_closed_weekend", date=today.isoformat(),
                    weekday=today.strftime("%A"))
        raise MarketClosed(f"{today} est un {today.strftime('%A')}, BRVM fermee")

    logger.info("daily_scraping_start", time=started.isoformat())

    brvm_prices = []
    sika_prices = []

    # --- 1. Source primaire : BRVM officiel ---
    try:
        brvm_prices = await BRVMScraper(headless=True).fetch()
        logger.info("brvm_ok", count=len(brvm_prices))
    except Exception as exc:  # noqa: BLE001
        logger.error("brvm_failed", error=str(exc)[:300])

    # --- 2. Source secondaire : Sika ---
    try:
        sika_prices = await SikaScraper().fetch()
        logger.info("sika_ok", count=len(sika_prices))
    except Exception as exc:  # noqa: BLE001
        logger.error("sika_failed", error=str(exc)[:300])

    # --- 3. Selection de la source + fusion ---
    if brvm_prices and sika_prices:
        report = cross_validate(primary=brvm_prices, secondary=sika_prices)
        logger.info(
            "cross_validation",
            matched=len(report.matched_tickers),
            divergent=len(report.divergent_tickers),
        )
        final_prices = merge_prices(primary=brvm_prices, secondary=sika_prices)
    elif brvm_prices:
        final_prices = brvm_prices
        logger.warning("using_brvm_only", count=len(brvm_prices))
    elif sika_prices:
        final_prices = sika_prices
        logger.warning("using_sika_fallback", count=len(sika_prices))
    else:
        # GARDE-FOU : sans cette branche, final_prices n'existe pas et le
        # script plante avec UnboundLocalError (bug du 02/07/2026, jour
        # sans connexion Internet).
        logger.error("no_source_available")
        raise NoDataAvailable(
            "Aucune source de prix disponible (BRVM et Sika ont echoue). "
            "Verifier la connexion Internet."
        )

    if not final_prices:
        raise NoDataAvailable("Les scrapers ont repondu mais sans aucun prix.")

    # --- 3bis. Garde-fou seance publiee ---
    traded = sum(1 for p in final_prices if (p.volume or 0) > 0)
    ratio = traded / len(final_prices)
    if ratio < MIN_TRADED_RATIO and not force:
        logger.warning(
            "session_not_published",
            traded=traded, total=len(final_prices), ratio=round(ratio, 3),
        )
        raise SessionNotPublished(
            f"seulement {traded} titre(s) sur {len(final_prices)} ont echange "
            f"({ratio:.0%}) : la seance n'est probablement pas encore publiee. "
            f"La BRVM cloture a 15h00, publication vers 15h15."
        )

    # --- 3ter. Garde-fou seance dupliquee ---
    async with db_session() as session:
        previous = (
            await session.execute(
                text("""
                    SELECT c.ticker, p.close_price, p.volume
                    FROM prices p JOIN companies c ON c.id = p.company_id
                    WHERE p.trade_date = (
                        SELECT MAX(trade_date) FROM prices WHERE trade_date < :d
                    )
                """),
                {"d": today},
            )
        ).all()

    if previous and not force:
        before = {
            r[0]: (float(r[1]), int(r[2] or 0)) for r in previous
        }
        comparable = identical = 0
        for p in final_prices:
            ref = before.get(p.ticker)
            if ref is None:
                continue
            comparable += 1
            if (
                abs(float(p.close_price) - ref[0]) < 1e-6
                and int(p.volume or 0) == ref[1]
            ):
                identical += 1

        if comparable >= 20:
            ratio = identical / comparable
            if ratio >= MAX_IDENTICAL_RATIO:
                logger.warning(
                    "session_duplicate",
                    identical=identical, comparable=comparable,
                    ratio=round(ratio, 3),
                )
                raise SessionDuplicate(
                    f"{identical} titres sur {comparable} ont un cours ET un "
                    f"volume identiques a la seance precedente ({ratio:.0%}) : "
                    f"la BRVM etait probablement fermee (jour ferie). "
                    f"Sika rejoue alors la derniere seance cotee."
                )

    # --- 4. Persistance ---
    async with db_session() as session:
        repo = PriceRepository(session)
        result = await repo.upsert_batch(final_prices)
    logger.info("persisted", **result)

    # --- 5. Anomalies ---
    tickers = {p.ticker for p in final_prices}
    total_anomalies = 0
    async with db_session() as session:
        repo = PriceRepository(session)
        for ticker in tickers:
            anomalies = await repo.detect_anomalies(ticker, lookback_days=30)
            total_anomalies += len(anomalies)
    if total_anomalies:
        logger.warning("anomalies_found", count=total_anomalies)

    duration = (datetime.now(UTC) - started).total_seconds()
    logger.info(
        "daily_scraping_done",
        persisted=result["inserted"],
        anomalies=total_anomalies,
        duration_s=round(duration, 1),
    )
    return result["inserted"]


async def main(force: bool) -> None:
    code = 0
    try:
        count = await run(force=force)
        print(f"OK : {count} prix persistes")
    except MarketClosed as exc:
        # Pas une erreur : rien a faire aujourd'hui
        print(f"IGNORE : {exc}")
        code = 0
    except SessionNotPublished as exc:
        # Pas une erreur non plus : il faut simplement attendre la cloture.
        # Le code 1 empeche les etapes suivantes de travailler sur du vide.
        print(f"ATTENDRE : {exc}")
        code = 1
    except SessionDuplicate as exc:
        # Jour ferie : rien a enregistrer, ce n'est pas une panne.
        print(f"IGNORE : {exc}")
        code = 0
    except NoDataAvailable as exc:
        logger.error("daily_scraping_no_data", reason=str(exc))
        print(f"ECHEC (pas de donnees) : {exc}")
        code = 1
    except Exception as exc:  # noqa: BLE001
        logger.exception("daily_scraping_fatal")
        print(f"ECHEC : {exc}")
        code = 1
    finally:
        await close_db()
    sys.exit(code)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--force",
        action="store_true",
        help="Scraper meme le week-end ou avant cloture (rattrapage manuel)",
    )
    args = parser.parse_args()
    asyncio.run(main(args.force))