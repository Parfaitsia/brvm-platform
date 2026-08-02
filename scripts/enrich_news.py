"""Recupere le contenu des publications et en produit un resume pedagogique.

A lancer apres collect_news.py. Traite les articles dont le contenu n'a
pas encore ete recupere, du plus recent au plus ancien.

Le resume est stocke dans news.summary, le texte integral dans
news.content, et l'appreciation dans sentiment_score / sentiment_label.

Usage :
    python scripts/enrich_news.py                # 15 publications
    python scripts/enrich_news.py --limit 40
    python scripts/enrich_news.py --retry        # retente les echecs
    python scripts/enrich_news.py --show SNTS    # affiche ce qui est stocke
"""

import argparse
import asyncio
import os

import httpx
from sqlalchemy import text

from app.core.database import close_db, db_session
from app.core.logging import configure_logging, get_logger
from app.services.news_content import (
    HEADERS,
    ContentUnavailable,
    fetch_content,
)
from app.services.news_summary import (
    DailyQuotaExhausted,
    active_provider,
    get_api_key,
    summarize,
)

configure_logging()
logger = get_logger("enrich_news")

RATE_LIMIT = 2.0

# Cadence entre deux appels au modele.
#
# Groq limite les JETONS par minute : un resume en consomme ~2 250 pour un
# palier gratuit d'environ 6 000, soit deux appels seulement. Il faut donc
# espacer largement.
#
# En local, aucune limite : l'appel lui-meme prend deja 60 a 90 secondes et
# rien ne sert d'attendre en plus.
LLM_PAUSE_REMOTE = float(os.getenv("LLM_PAUSE_SECONDS", "28"))
LLM_PAUSE_LOCAL = 1.0
# Marqueur stocke dans content quand la recuperation a echoue, pour ne pas
# retenter indefiniment les memes articles inaccessibles.
FAILED_PREFIX = "[INDISPONIBLE]"


async def pending(session, limit: int, retry: bool) -> list:
    """Publications a traiter.

    Trois cas sont repris :
    - contenu jamais recupere ;
    - contenu present mais resume manquant (ex. cle Groq absente lors du
      premier passage) — on reutilise alors le contenu deja en base ;
    - avec --retry, les publications marquees indisponibles.

    Le contenu deja stocke est renvoye pour eviter un telechargement inutile.
    """
    # ATTENTION : news.summary contient d'abord le chapeau fourni par Sika,
    # ecrit par collect_news.py. Il ne peut donc pas servir de marqueur
    # "deja enrichi". On utilise sentiment_label, que seul le resume
    # pedagogique renseigne.
    clauses = [
        "n.content IS NULL",
        f"(n.content IS NOT NULL AND n.content NOT LIKE '{FAILED_PREFIX}%'"
        " AND n.sentiment_label IS NULL)",
    ]
    if retry:
        clauses.append(f"n.content LIKE '{FAILED_PREFIX}%'")

    rows = (
        await session.execute(
            text(f"""
                SELECT n.id, n.title, n.source_url, c.ticker, n.content
                FROM news n LEFT JOIN companies c ON c.id = n.company_id
                WHERE {' OR '.join(clauses)}
                ORDER BY n.published_at DESC
                LIMIT :lim
            """),
            {"lim": limit},
        )
    ).all()
    return rows


# Petits conteneurs pour partager l'etat avec la fonction de stockage
summarized_ref = [0]
_last_had_summary = [False]


def _join_sentences(parts: list[str]) -> str:
    """Assemble les blocs du resume en s'assurant de la ponctuation.

    Sans cette precaution on obtient des enchainements illisibles du type
    "...a la BRVM Le mecanisme economique est...".
    """
    cleaned: list[str] = []
    for part in parts:
        text = (part or "").strip()
        if not text:
            continue
        if text[-1] not in ".!?":
            text += "."
        cleaned.append(text)
    return " ".join(cleaned)


async def _summarize_and_store(nid: int, title: str, content: str, tag: str) -> None:
    """Produit le resume et l'enregistre, ou stocke le contenu brut."""
    result = summarize(title, content)
    _last_had_summary[0] = result is not None

    async with db_session() as session:
        if result:
            resume = _join_sentences([
                result["resume"], result["effet"], result["pourquoi"],
            ])
            label = (
                "POSITIF" if result["sentiment"] >= 0.25
                else "NEGATIF" if result["sentiment"] <= -0.25
                else "NEUTRE"
            )
            await session.execute(
                text("""
                    UPDATE news
                    SET content = :c, summary = :s,
                        sentiment_score = :sc, sentiment_label = :sl
                    WHERE id = :i
                """),
                {"c": content, "s": resume, "sc": result["sentiment"],
                 "sl": label, "i": nid},
            )
            print(f"  [{tag:<6}] {label:<7} {title[:52]}")
            print(f"           {result['resume'][:100]}")
            if result["flagged"]:
                print(f"           /!\\ societes ajoutees par le modele, "
                      f"ignorees : {result['flagged']}")
        else:
            await session.execute(
                text("UPDATE news SET content = :c WHERE id = :i"),
                {"c": content, "i": nid},
            )
            print(f"  [{tag:<6}] BRUT    {title[:52]} "
                  f"({len(content):,} car., pas de resume)")


async def main(args) -> None:
    if not get_api_key():
        print("\n  Cle GROQ_API_KEY introuvable (ni dans l'environnement,")
        print("  ni dans le fichier .env). Le contenu sera recupere et")
        print("  stocke, mais aucun resume ne sera genere.")

    async with db_session() as session:
        rows = await pending(session, args.limit, args.retry)

    if not rows:
        print("\n  Toutes les publications ont deja ete traitees.")
        print("  Utiliser --retry pour retenter celles qui ont echoue.")
        await close_db()
        return

    provider = active_provider()
    local = provider == "ollama"
    pause = LLM_PAUSE_LOCAL if local else LLM_PAUSE_REMOTE

    print(f"\n  {len(rows)} publication(s) a traiter")
    if local:
        print(f"  Modele local ({provider}) : aucune limite de quota.")
        print(f"  Compter environ 1 a 2 min par resume selon la machine.")
    else:
        print(f"  Modele distant ({provider}) : un resume toutes les "
              f"{pause:.0f} s (limite de jetons par minute).")
        print(f"  Duree estimee : {len(rows) * pause / 60:.0f} min")
    print()
    ok = failed = 0
    summarized_ref[0] = 0

    async with httpx.AsyncClient(headers=HEADERS, follow_redirects=True) as client:
        for nid, title, url, ticker, stored in rows:
            tag = ticker or "—"

            # Contenu deja en base et exploitable : on ne retelecharge pas,
            # il ne manque que le resume.
            if stored and not stored.startswith(FAILED_PREFIX):
                ok += 1
                try:
                    await _summarize_and_store(nid, title, stored, tag)
                except DailyQuotaExhausted:
                    print("\n  QUOTA JOURNALIER GROQ EPUISE.")
                    print("  Les contenus restent en base ; relancer demain")
                    print("  reprendra exactement la ou on s'est arrete.")
                    break
                summarized_ref[0] += 1 if _last_had_summary[0] else 0
                await asyncio.sleep(pause)
                continue

            try:
                content = await fetch_content(client, url)
            except ContentUnavailable as exc:
                failed += 1
                print(f"  [{tag:<6}] IGNORE  {title[:52]}")
                print(f"           {exc}")
                async with db_session() as session:
                    await session.execute(
                        text("UPDATE news SET content = :c WHERE id = :i"),
                        {"c": f"{FAILED_PREFIX} {exc}", "i": nid},
                    )
                await asyncio.sleep(RATE_LIMIT)
                continue
            except Exception as exc:  # noqa: BLE001
                failed += 1
                logger.error("fetch_failed", id=nid, error=str(exc)[:150])
                await asyncio.sleep(RATE_LIMIT)
                continue

            ok += 1
            try:
                await _summarize_and_store(nid, title, content, tag)
            except DailyQuotaExhausted:
                print("\n  QUOTA JOURNALIER GROQ EPUISE.")
                print("  Les contenus restent en base ; relancer demain")
                print("  reprendra exactement la ou on s'est arrete.")
                break
            summarized_ref[0] += 1 if _last_had_summary[0] else 0
            await asyncio.sleep(RATE_LIMIT)

    print(f"\n  {'-'*62}")
    print(f"  Traitees : {ok}   Resumees : {summarized_ref[0]}   Ignorees : {failed}")
    await close_db()


async def show(ticker: str) -> None:
    async with db_session() as session:
        rows = (
            await session.execute(
                text("""
                    SELECT n.published_at, n.title, n.summary,
                           n.sentiment_label, n.sentiment_score
                    FROM news n JOIN companies c ON c.id = n.company_id
                    WHERE c.ticker = :t AND n.summary IS NOT NULL
                    ORDER BY n.published_at DESC LIMIT 10
                """),
                {"t": ticker.upper()},
            )
        ).all()
    if not rows:
        print(f"\n  Aucun resume disponible pour {ticker.upper()}.")
    for pub, title, summary, label, score in rows:
        print(f"\n  {pub:%d/%m/%Y}  [{label} {float(score):+.2f}]")
        print(f"  {title}")
        print(f"  {summary}")
    await close_db()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=15)
    parser.add_argument("--retry", action="store_true",
                        help="Retenter les publications en echec")
    parser.add_argument("--show", metavar="TICKER",
                        help="Afficher les resumes d'un titre")
    args = parser.parse_args()
    if args.show:
        asyncio.run(show(args.show))
    else:
        asyncio.run(main(args))