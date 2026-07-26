"""Evalue a posteriori les predictions archivees (paper trading).

Pour chaque prediction dont l'horizon est ecoule, compare la prevision au
resultat reel. C'est le SEUL test qu'aucun sur-ajustement ne peut fausser :
les predictions ont ete faites avant de connaitre la suite.

Usage :
    python scripts/evaluate_predictions.py
    python scripts/evaluate_predictions.py --horizon 90
"""

import argparse
import asyncio

import pandas as pd
from sqlalchemy import text

from app.core.database import close_db, db_session
from app.core.logging import configure_logging
from app.ml.dataset import HORIZONS
from app.ml.strategy import CONFIG

configure_logging()

# Seuils de classification par horizon (identiques a l'entrainement)
THRESHOLDS = {cfg["days"]: cfg["threshold"] for cfg in HORIZONS.values()}


async def fetch_matured(session, horizon_days: int | None) -> pd.DataFrame:
    """Recupere les predictions dont l'horizon est ecoule, avec le prix reel.

    Le prix de sortie est celui de la 1re seance >= as_of_date + horizon
    (en jours calendaires, approximation raisonnable).
    """
    clause = "AND pr.horizon_days = :hd" if horizon_days else ""
    sql = f"""
        SELECT c.ticker,
               pr.as_of_date,
               pr.horizon_days,
               pr.probability_up,
               p0.close_price AS price_start,
               (SELECT p1.close_price FROM prices p1
                 WHERE p1.company_id = pr.company_id
                   AND p1.trade_date >= pr.as_of_date + pr.horizon_days
                 ORDER BY p1.trade_date LIMIT 1) AS price_end
        FROM predictions pr
        JOIN companies c ON c.id = pr.company_id
        JOIN prices p0 ON p0.company_id = pr.company_id
                      AND p0.trade_date = pr.as_of_date
        WHERE pr.as_of_date + pr.horizon_days <= CURRENT_DATE
        {clause}
        ORDER BY pr.as_of_date, c.ticker
    """
    params = {"hd": horizon_days} if horizon_days else {}
    rows = (await session.execute(text(sql), params)).all()
    df = pd.DataFrame(
        rows,
        columns=["ticker", "as_of_date", "horizon_days", "p_up",
                 "price_start", "price_end"],
    )
    if df.empty:
        return df
    df = df.dropna(subset=["price_end"])
    for c in ("p_up", "price_start", "price_end"):
        df[c] = df[c].astype(float)
    df["actual_return"] = df["price_end"] / df["price_start"] - 1
    return df


def report(df: pd.DataFrame) -> None:
    for hd, grp in df.groupby("horizon_days"):
        thr = THRESHOLDS.get(hd, 0.05)
        actual_up = grp["actual_return"] > thr

        print(f"\n{'='*70}")
        print(f"  HORIZON {hd} JOURS — {len(grp)} predictions arrivees a terme")
        print(f"  Periode : {grp['as_of_date'].min()} -> {grp['as_of_date'].max()}")
        print(f"{'='*70}")
        print(f"  Taux de hausse reel (> +{thr:.0%}) : {actual_up.mean()*100:.1f}%")

        print(f"\n  Fiabilite par tranche de conviction :")
        print(f"  {'Tranche':<14}{'N':>6}{'Hausse reelle':>16}{'Rdt moyen':>12}")
        print(f"  {'-'*48}")
        bins = [0, .4, .5, .6, .7, .8, 1.01]
        labels = ["<40%", "40-50%", "50-60%", "60-70%", "70-80%", ">80%"]
        grp = grp.copy()
        grp["bucket"] = pd.cut(grp["p_up"], bins=bins, labels=labels, right=False)
        for lab in labels:
            sub = grp[grp["bucket"] == lab]
            if len(sub) == 0:
                continue
            hit = (sub["actual_return"] > thr).mean()
            print(f"  {lab:<14}{len(sub):>6}{hit*100:>15.1f}%{sub['actual_return'].mean()*100:>11.1f}%")

        # Zone de decision de la strategie
        sig = grp[grp["p_up"] >= CONFIG["threshold_up"]]
        if len(sig):
            hit = (sig["actual_return"] > thr).mean()
            print(f"\n  ZONE SIGNAL (conviction >= {CONFIG['threshold_up']:.0%}) :")
            print(f"    {len(sig)} signaux | hausse reelle {hit*100:.1f}% | "
                  f"rendement moyen {sig['actual_return'].mean()*100:+.1f}%")
            print(f"    Reference backtest : ~68% de reussite attendus")
        else:
            print(f"\n  Aucun signal >= {CONFIG['threshold_up']:.0%} encore arrive a terme.")


async def main(horizon: int | None) -> None:
    async with db_session() as session:
        df = await fetch_matured(session, horizon)

    if df.empty:
        print("\nAucune prediction arrivee a terme pour l'instant.")
        print("Normal si tu viens de demarrer : il faut attendre que")
        print("l'horizon s'ecoule (5j, 30j ou 90j selon le modele).")
        print("\nLance generate_signals.py chaque jour et reviens plus tard.")
        await close_db()
        return

    report(df)

    print(f"\n  RAPPEL : ces resultats sont du VRAI out-of-sample.")
    print(f"  Aucune optimisation posterieure n'a pu les flatter.")
    await close_db()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--horizon", type=int, help="Filtrer sur un horizon (5, 30, 90)")
    args = parser.parse_args()
    asyncio.run(main(args.horizon))
