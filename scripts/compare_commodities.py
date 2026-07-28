"""Mesure si les features matieres premieres ameliorent la prediction.

Le protocole est le seul juge acceptable : memes folds, memes tickers,
memes labels. Seule difference, la presence ou l'absence des cinq features
liees aux matieres premieres.

ATTENTION : ces features n'existent pas avant 2018 pour le sucre et le
coton, et les series ont des trous. Le dataset enrichi perd donc des
lignes. La comparaison porte volontairement sur le MEME sous-ensemble de
lignes dans les deux cas, pour que l'ecart mesure l'apport des features
et non la difference de taille d'echantillon.

Usage :
    python scripts/compare_commodities.py
    python scripts/compare_commodities.py --horizon 5
"""

import argparse
import asyncio
from pathlib import Path

import numpy as np
import pandas as pd
from sqlalchemy import text

from app.core.database import close_db, db_session
from app.core.logging import configure_logging
from app.ml.dataset import FEATURE_COLUMNS, HORIZONS, build_ticker_dataset
from app.ml.features.commodities import (
    FEATURE_COLUMNS as COMM_COLUMNS,
    TICKER_COMMODITY,
    attach_commodity_features,
    build_commodity_panel,
)
from app.ml.training import evaluate_walk_forward

configure_logging()


async def load_commodity_series(session) -> dict[str, pd.DataFrame]:
    rows = (
        await session.execute(
            text("""
                SELECT indicator_code, observation_date, value
                FROM macro_indicators
                ORDER BY indicator_code, observation_date
            """)
        )
    ).all()
    df = pd.DataFrame(rows, columns=["code", "observation_date", "value"])
    return {c: g[["observation_date", "value"]].copy()
            for c, g in df.groupby("code")}


async def load_ohlcv(session, ticker: str) -> pd.DataFrame:
    rows = (
        await session.execute(
            text("""
                SELECT p.trade_date, p.open_price, p.high_price,
                       p.low_price, p.close_price, p.volume
                FROM prices p JOIN companies c ON c.id = p.company_id
                WHERE c.ticker = :t ORDER BY p.trade_date
            """),
            {"t": ticker},
        )
    ).all()
    df = pd.DataFrame(rows, columns=["trade_date", "open", "high", "low",
                                     "close", "volume"])
    if df.empty:
        return df
    for c in ("open", "high", "low", "close"):
        df[c] = df[c].astype(float)
    df["volume"] = df["volume"].fillna(0).astype(float)
    return df


async def build(horizon: str) -> tuple[pd.DataFrame, list[str]]:
    async with db_session() as session:
        tickers = (
            await session.execute(text("SELECT ticker FROM companies ORDER BY ticker"))
        ).scalars().all()
        series = await load_commodity_series(session)

    panel = build_commodity_panel(series)
    print(f"  Panel matieres : {panel.shape[1]} indicateurs, "
          f"{panel.shape[0]:,} jours")

    datasets = []
    for ticker in tickers:
        async with db_session() as session:
            df = await load_ohlcv(session, ticker)
        if df.empty:
            continue
        ds, _ = build_ticker_dataset(df, ticker, with_garch=False)
        if ds is None:
            continue
        ds = attach_commodity_features(ds, ticker, panel)
        datasets.append(ds)

    full = pd.concat(datasets, ignore_index=True)
    await close_db()
    return full, tickers


def main(horizon: str, folds: int) -> None:
    print(f"\nConstruction du dataset enrichi (horizon {horizon})...")
    full, _ = asyncio.run(build(horizon))

    label_col = f"label_{horizon}"
    base_cols = list(FEATURE_COLUMNS)
    rich_cols = base_cols + list(COMM_COLUMNS)

    # Sous-ensemble commun : lignes exploitables par les DEUX variantes.
    # Sans cette precaution, on comparerait aussi des tailles d'echantillon
    # differentes et l'ecart ne voudrait plus rien dire.
    mask = (
        (full[label_col] >= 0)
        & full[rich_cols].notna().all(axis=1)
    )
    subset = full[mask]

    n_all = int(((full[label_col] >= 0) & full[base_cols].notna().all(axis=1)).sum())
    print(f"\n  Lignes utilisables sans matieres : {n_all:,}")
    print(f"  Lignes utilisables avec matieres : {len(subset):,} "
          f"({len(subset)/n_all*100:.0f}% du total)")
    print(f"  Tickers rattaches a une matiere  : {len(TICKER_COMMODITY)}")

    if len(subset) < 5000:
        print("\n  Trop peu de lignes communes : comparaison non concluante.")
        return

    y = subset[label_col].astype("int8")
    meta = subset[["ticker", "trade_date", f"future_return_{horizon}"]].copy()

    results = {}
    for name, cols in (("SANS matieres", base_cols), ("AVEC matieres", rich_cols)):
        print(f"\n  Walk-forward {name} ({len(cols)} features)...")
        X = subset[cols].astype("float32")
        res, imp = evaluate_walk_forward(X, y, meta, horizon=horizon, n_folds=folds)
        accs = [r.accuracy for r in res]
        bases = [r.baseline_accuracy for r in res]
        ups = [r.per_class_precision.get("UP") for r in res
               if r.per_class_precision.get("UP") is not None]
        results[name] = {
            "acc": float(np.mean(accs)),
            "base": float(np.mean(bases)),
            "edge": float(np.mean(accs) - np.mean(bases)),
            "up": float(np.mean(ups)) if ups else None,
            "folds": accs,
            "imp": imp,
        }

    print(f"\n{'='*70}")
    print(f"  COMPARAISON — horizon {horizon}, {len(subset):,} lignes communes")
    print(f"{'='*70}")
    print(f"  {'VARIANTE':<16}{'PRECISION':>11}{'BASELINE':>10}{'EDGE':>9}{'UP':>8}")
    print(f"  {'-'*66}")
    for name, r in results.items():
        up = f"{r['up']*100:.0f}%" if r["up"] else "—"
        print(f"  {name:<16}{r['acc']*100:>10.1f}%{r['base']*100:>9.1f}%"
              f"{r['edge']*100:>+8.1f}{up:>8}")

    a, b = results["SANS matieres"], results["AVEC matieres"]
    delta = (b["edge"] - a["edge"]) * 100
    print(f"  {'-'*66}")
    print(f"  Ecart d'avantage : {delta:+.2f} point(s)")

    print(f"\n  Detail par fold :")
    print(f"  {'FOLD':<6}{'SANS':>9}{'AVEC':>9}{'ECART':>9}")
    for i, (x, y_) in enumerate(zip(a["folds"], b["folds"])):
        print(f"  {i:<6}{x*100:>8.1f}%{y_*100:>8.1f}%{(y_-x)*100:>+8.1f}")

    if not b["imp"].empty:
        comm_rank = {c: (list(b["imp"].index).index(c) + 1)
                     for c in COMM_COLUMNS if c in b["imp"].index}
        print(f"\n  Rang des features matieres sur {len(b['imp'])} :")
        for c, rank in sorted(comm_rank.items(), key=lambda kv: kv[1]):
            print(f"    {rank:>2}. {c}  ({b['imp'][c]:.3f})")

    print(f"\n  LECTURE :")
    if delta > 1.0:
        print("  Les matieres premieres apportent un gain net. A conserver.")
    elif delta < -1.0:
        print("  Les matieres premieres degradent la prediction. A abandonner.")
    else:
        print("  Effet indistinguable du bruit. Par principe de simplicite,")
        print("  garder la version sans : moins de dependances, moins de")
        print("  points de rupture.")
    print("  Un ecart inferieur a 1 point sur 5 folds n'est pas significatif")
    print("  compte tenu de la taille effective de l'echantillon.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--horizon", default="90d", choices=list(HORIZONS.keys()))
    parser.add_argument("--folds", type=int, default=5)
    args = parser.parse_args()
    main(args.horizon, args.folds)
