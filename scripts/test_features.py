"""Teste les features sur les vraies donnees BRVM en DB."""
import asyncio
import pandas as pd
from sqlalchemy import select
from app.core.database import db_session, close_db
from app.models.market import Company, Price
from app.ml.features.technical import compute_technical_features


async def main():
    async with db_session() as session:
        # Recupere l'historique de SNTS (Sonatel)
        stmt = (
            select(Price.trade_date, Price.close_price, Price.volume)
            .join(Company)
            .where(Company.ticker == "SNTS")
            .order_by(Price.trade_date)
        )
        rows = (await session.execute(stmt)).all()

    if not rows:
        print("Aucune donnee SNTS en DB")
        await close_db()
        return

    df = pd.DataFrame(rows, columns=["trade_date", "close", "volume"])
    df["close"] = df["close"].astype(float)
    df["volume"] = df["volume"].astype(float)

    print(f"\n{len(df)} jours de donnees SNTS\n")

    result = compute_technical_features(df)

    # Affiche les dernieres lignes avec quelques features
    cols = ["trade_date", "close", "rsi_14", "macd", "sma_20", "momentum_20"]
    print(result[cols].tail(10).to_string(index=False))

    print("\nNOTE : la plupart des features sont NaN car il faut")
    print("au moins 14-200 jours d'historique. Reviens quand ta DB")
    print("aura accumule plus de donnees (ou apres import BRVM).")

    await close_db()


if __name__ == "__main__":
    asyncio.run(main())