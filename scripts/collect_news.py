"""Collecte les actualites Sika et les archive en base.

A lancer chaque jour apres le scraping. Idempotent : la contrainte unique
sur source_url_hash empeche les doublons.

Usage :
    python scripts/collect_news.py
    python scripts/collect_news.py --debug     # inspecte sans rien ecrire
    python scripts/collect_news.py --show 20   # affiche les dernieres en base
"""

import argparse
import asyncio

from sqlalchemy import text

from app.core.database import close_db, db_session
from app.core.logging import configure_logging
from app.services.sika_news import FEEDS, fetch_all, parse_feed

configure_logging()


async def debug() -> None:
    """Affiche ce que le parser trouve, sans ecrire en base."""
    import httpx
    from app.services.sika_news import HEADERS

    async with httpx.AsyncClient(headers=HEADERS, follow_redirects=True) as client:
        for feed, url in FEEDS.items():
            print(f"\n{'='*72}")
            print(f"  {feed.upper()} — {url}")
            print(f"{'='*72}")
            try:
                r = await client.get(url, timeout=30)
                print(f"  HTTP {r.status_code}, {len(r.text):,} caracteres")
                items = parse_feed(r.text, feed)
                print(f"  {len(items)} article(s) extrait(s), "
                      f"{sum(1 for i in items if i.ticker)} rattache(s) a un titre\n")
                for it in items[:8]:
                    tk = it.ticker or "—"
                    print(f"  [{tk:<6}] {it.published_at:%d/%m/%Y %H:%M}  {it.title[:70]}")
                    if it.summary:
                        print(f"           {it.summary[:90]}...")
            except Exception as exc:  # noqa: BLE001
                print(f"  ECHEC : {type(exc).__name__}: {exc}")


async def show(limit: int) -> None:
    async with db_session() as session:
        rows = (
            await session.execute(
                text("""
                    SELECT COALESCE(c.ticker, '—'), n.published_at, n.title
                    FROM news n LEFT JOIN companies c ON c.id = n.company_id
                    ORDER BY n.published_at DESC LIMIT :n
                """),
                {"n": limit},
            )
        ).all()
    print(f"\n  {len(rows)} actualite(s) en base :\n")
    for tk, pub, title in rows:
        print(f"  [{tk:<6}] {pub:%d/%m/%Y %H:%M}  {title[:72]}")
    await close_db()


async def collect() -> None:
    items = await fetch_all()
    if not items:
        print("Aucune actualite recuperee.")
        await close_db()
        return

    inserted = 0
    linked = 0
    async with db_session() as session:
        for it in items:
            cid = None
            if it.ticker:
                cid = (
                    await session.execute(
                        text("SELECT id FROM companies WHERE ticker = :t"),
                        {"t": it.ticker},
                    )
                ).scalar()
                if cid:
                    linked += 1

            res = await session.execute(
                text("""
                    INSERT INTO news
                        (company_id, source, source_url, source_url_hash,
                         title, summary, published_at, language, topics)
                    VALUES
                        (:cid, 'SIKA', :url, :hash, :title, :summary,
                         :pub, 'fr', ARRAY[:feed])
                    ON CONFLICT (source_url_hash) DO NOTHING
                    RETURNING id
                """),
                {
                    "cid": cid, "url": it.url, "hash": it.url_hash,
                    "title": it.title, "summary": it.summary,
                    "pub": it.published_at, "feed": it.feed,
                },
            )
            if res.scalar() is not None:
                inserted += 1

    print(f"\n  {len(items)} article(s) lu(s), {inserted} nouveau(x), "
          f"{linked} rattache(s) a une societe cotee")
    if inserted == 0:
        print("  (aucune nouveaute : les articles etaient deja archives)")
    await close_db()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--debug", action="store_true",
                        help="Inspecter le parsing sans ecrire en base")
    parser.add_argument("--show", type=int, metavar="N",
                        help="Afficher les N dernieres actualites en base")
    args = parser.parse_args()

    if args.debug:
        asyncio.run(debug())
    elif args.show:
        asyncio.run(show(args.show))
    else:
        asyncio.run(collect())
