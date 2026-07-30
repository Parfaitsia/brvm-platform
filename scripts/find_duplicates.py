"""Detecte les societes presentes en double dans la base.

Certaines valeurs ont ete renommees (Crown Siem est devenue Eviosys
Packaging, Sivom est devenue Erium) et le mapping vers Sika pointait deux
tickers vers la meme page : les memes cotations ont donc ete enregistrees
sous deux identifiants.

Le script ne modifie rien : il compare les series et rapporte les preuves.
Deux tickers sont juges identiques si, sur leurs seances communes, les
cloture ET les volumes coincident dans plus de 95 % des cas.

Usage :
    python scripts/find_duplicates.py
    python scripts/find_duplicates.py --clean    # desactive les doublons
"""

import argparse
import asyncio

import pandas as pd
from sqlalchemy import text

from app.core.database import close_db, db_session
from app.core.logging import configure_logging

configure_logging()

MATCH_THRESHOLD = 0.95   # part de seances identiques pour conclure au doublon
# Un doublon peut n'avoir que quelques seances : c'est justement le cas
# d'un ticker cree par erreur recemment, dont l'homologue porte tout
# l'historique. Exiger 30 seances communes les rendait invisibles.
MIN_COMMON_DAYS = 5


async def load_series(session) -> dict[str, pd.DataFrame]:
    rows = (
        await session.execute(
            text("""
                SELECT c.ticker, p.trade_date, p.close_price, p.volume
                FROM prices p JOIN companies c ON c.id = p.company_id
                ORDER BY c.ticker, p.trade_date
            """)
        )
    ).all()
    df = pd.DataFrame(rows, columns=["ticker", "date", "close", "volume"])
    df["close"] = df["close"].astype(float)
    df["volume"] = df["volume"].fillna(0).astype(float)
    return {t: g.set_index("date") for t, g in df.groupby("ticker")}


def compare(a: pd.DataFrame, b: pd.DataFrame) -> dict | None:
    """Compare deux series sur leurs seances communes."""
    common = a.index.intersection(b.index)
    if len(common) < MIN_COMMON_DAYS:
        return None

    same_close = (a.loc[common, "close"] == b.loc[common, "close"]).mean()
    same_volume = (a.loc[common, "volume"] == b.loc[common, "volume"]).mean()
    return {
        "common_days": len(common),
        "same_close": float(same_close),
        "same_volume": float(same_volume),
        "is_duplicate": same_close >= MATCH_THRESHOLD
        and same_volume >= MATCH_THRESHOLD,
    }


async def main(clean: bool) -> None:
    async with db_session() as session:
        series = await load_series(session)

    tickers = sorted(series)
    print(f"\n  Comparaison de {len(tickers)} tickers "
          f"({len(tickers)*(len(tickers)-1)//2:,} paires)...\n")

    duplicates = []
    suspects = []
    for i, t1 in enumerate(tickers):
        for t2 in tickers[i + 1:]:
            res = compare(series[t1], series[t2])
            if not res:
                continue
            if res["is_duplicate"]:
                duplicates.append((t1, t2, res))
            elif res["same_close"] >= 0.60 and res["same_volume"] >= 0.60:
                # Recouvrement partiel : souvent un doublon apparu
                # recemment, dont les series anciennes different encore.
                suspects.append((t1, t2, res))

    if suspects:
        print(f"  {len(suspects)} paire(s) partiellement identique(s), "
              f"a examiner :")
        for t1, t2, r in suspects:
            print(f"    {t1} / {t2} : {r['common_days']} seances communes, "
                  f"{r['same_close']*100:.0f}% de cloture identiques")
        print()

    if not duplicates:
        print("  Aucun doublon detecte.")
        await close_db()
        return

    print(f"  {len(duplicates)} paire(s) identique(s) :\n")
    print(f"  {'PAIRE':<16}{'SEANCES':>9}{'CLOTURES':>10}{'VOLUMES':>10}"
          f"{'HISTORIQUE':>26}")
    print(f"  {'-'*71}")

    decisions = []
    for t1, t2, res in duplicates:
        n1, n2 = len(series[t1]), len(series[t2])
        # On conserve la serie la plus longue : c'est celle qui porte
        # l'historique le plus complet.
        keep, drop = (t1, t2) if n1 >= n2 else (t2, t1)
        decisions.append((keep, drop))
        print(f"  {t1} / {t2:<9}{res['common_days']:>9}"
              f"{res['same_close']*100:>9.0f}%{res['same_volume']*100:>9.0f}%"
              f"   {t1} {n1} seances, {t2} {n2}")
        print(f"  {'':<16}-> conserver {keep}, desactiver {drop}")

    if not clean:
        print(f"\n  Aucune modification. Relancer avec --clean pour appliquer.")
        await close_db()
        return

    print(f"\n  Application...")
    async with db_session() as session:
        for keep, drop in decisions:
            await session.execute(
                text("""
                    UPDATE companies
                    SET is_active = FALSE,
                        name = name || ' [doublon de ' || :keep || ']'
                    WHERE ticker = :drop AND is_active IS TRUE
                """),
                {"keep": keep, "drop": drop},
            )
            print(f"    {drop} desactive (doublon de {keep})")

    print(f"\n  Les prix restent en base : seule la societe est desactivee,")
    print(f"  ce qui la retire des cotations, des moyennes sectorielles et")
    print(f"  du dataset ML sans perdre d'historique.")
    await close_db()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--clean", action="store_true",
                        help="Desactiver les doublons detectes")
    args = parser.parse_args()
    asyncio.run(main(args.clean))