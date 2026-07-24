"""Construit le dataset ML complet depuis la DB et le sauvegarde en Parquet.

Usage :
    python scripts\build_dataset.py           # tous les tickers eligibles
    python scripts\build_dataset.py --garch   # avec GARCH (plus lent)
"""

import argparse
import asyncio
from pathlib import Path

import pandas as pd
from sqlalchemy import select

from app.core.database import close_db, db_session
from app.core.logging import configure_logging
from app.ml.dataset import build_ticker_dataset
from app.models.market import Company, Price

configure_logging()

OUTPUT = Path("data/ml_dataset.parquet")


async def load_ticker_ohlcv(session, ticker: str) -> pd.DataFrame:
    stmt = (
        select(
            Price.trade_date,
            Price.open_price,
            Price.high_price,
            Price.low_price,
            Price.close_price,
            Price.volume,
        )
        .join(Company)
        .where(Company.ticker == ticker)
        .order_by(Price.trade_date)
    )
    rows = (await session.execute(stmt)).all()
    df = pd.DataFrame(
        rows, columns=["trade_date", "open", "high", "low", "close", "volume"]
    )
    for col in ("open", "high", "low", "close"):
        df[col] = df[col].astype(float)
    df["volume"] = df["volume"].fillna(0).astype(float)
    return df


async def main(with_garch: bool) -> None:
    async with db_session() as session:
        tickers = (
            (await session.execute(select(Company.ticker).order_by(Company.ticker)))
            .scalars()
            .all()
        )

    print(f"\n{len(tickers)} tickers en base. Construction du dataset...\n")
    datasets = []
    excluded = []

    for ticker in tickers:
        async with db_session() as session:
            df = await load_ticker_ohlcv(session, ticker)

        if df.empty:
            excluded.append((ticker, "aucune donnee"))
            continue

        ds, report = build_ticker_dataset(df, ticker, with_garch=with_garch)
        if ds is None:
            excluded.append((ticker, report.get("excluded", "?")))
        else:
            datasets.append(ds)
            outliers = report["cleaning"]["outliers_dropped"]
            extra = f" ({outliers} outliers nettoyes)" if outliers else ""
            print(f"  [OK] {ticker:6s} : {report['final_rows']:5d} lignes{extra}")

    print(f"\n--- Exclusions ({len(excluded)}) ---")
    for t, reason in excluded:
        print(f"  [--] {t:6s} : {reason}")

    if not datasets:
        print("\nAucun ticker eligible !")
        await close_db()
        return

    full = pd.concat(datasets, ignore_index=True)
    OUTPUT.parent.mkdir(exist_ok=True)
    for col in ("regime_trend", "regime_vol"):
        full[col] = full[col].astype("category")
    full.to_parquet(OUTPUT, index=False)

    print("\n=== DATASET FINAL ===")
    print(f"  Tickers inclus : {len(datasets)}")
    print(f"  Lignes totales : {len(full):,}")
    print(f"  Periode : {full['trade_date'].min()} -> {full['trade_date'].max()}")
    print(f"  Fichier : {OUTPUT} ({OUTPUT.stat().st_size / 1e6:.1f} Mo)")

    for h in ("5d", "30d", "90d"):
        dist = full[full[f"label_{h}"] >= 0][f"label_{h}"].value_counts(normalize=True)
        pct = {0: "DOWN", 1: "FLAT", 2: "UP"}
        parts = ", ".join(
            f"{pct[k]}={v*100:.0f}%" for k, v in sorted(dist.items())
        )
        print(f"  Labels {h:3s} : {parts}")

    await close_db()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--garch", action="store_true", help="Inclure GARCH (lent)")
    args = parser.parse_args()
    asyncio.run(main(args.garch))