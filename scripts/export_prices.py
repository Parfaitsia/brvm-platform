"""Exporte l'historique des cotations vers un fichier Excel.

Deux dispositions au choix :

  large  (defaut) : une colonne par titre, une ligne par seance.
                    Pratique pour comparer des titres ou tracer des
                    courbes dans Excel.
  long            : une ligne par titre et par seance, avec l'OHLCV
                    complet. Pratique pour un tableau croise dynamique
                    ou un retraitement.

Usage :
    python scripts/export_prices.py
    python scripts/export_prices.py --format long
    python scripts/export_prices.py --tickers SNTS,CBIBF --start 2024-01-01
    python scripts/export_prices.py --output C:/Users/Parfait/Desktop/brvm.xlsx
"""

import argparse
import asyncio
from datetime import date
from pathlib import Path

import pandas as pd
from sqlalchemy import text

from app.core.database import close_db, db_session
from app.core.logging import configure_logging

configure_logging()

DEFAULT_DIR = Path("exports")
# Excel plafonne a 1 048 576 lignes. Avec 110 000 prix on est loin du
# compte, mais la verification protege d'un export silencieusement tronque
# si la base grossit.
EXCEL_MAX_ROWS = 1_048_576


async def fetch(tickers: list[str] | None, start: date | None,
                end: date | None) -> pd.DataFrame:
    clauses = ["c.is_active IS TRUE"]
    params: dict = {}
    if tickers:
        clauses.append("c.ticker = ANY(:tk)")
        params["tk"] = tickers
    if start:
        clauses.append("p.trade_date >= :start")
        params["start"] = start
    if end:
        clauses.append("p.trade_date <= :end")
        params["end"] = end

    async with db_session() as session:
        rows = (
            await session.execute(
                text(f"""
                    SELECT c.ticker, c.name, c.sector, p.trade_date,
                           p.open_price, p.high_price, p.low_price,
                           p.close_price, p.volume, p.value_xof
                    FROM prices p
                    JOIN companies c ON c.id = p.company_id
                    WHERE {' AND '.join(clauses)}
                    ORDER BY c.ticker, p.trade_date
                """),
                params,
            )
        ).all()

    df = pd.DataFrame(rows, columns=[
        "Ticker", "Société", "Secteur", "Date",
        "Ouverture", "Plus haut", "Plus bas", "Clôture", "Volume", "Montant",
    ])
    if df.empty:
        return df
    df["Date"] = pd.to_datetime(df["Date"])
    for col in ("Ouverture", "Plus haut", "Plus bas", "Clôture", "Montant"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df["Volume"] = pd.to_numeric(df["Volume"], errors="coerce").fillna(0).astype(int)
    return df


def write_excel(df: pd.DataFrame, path: Path, layout: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)

    with pd.ExcelWriter(path, engine="openpyxl", datetime_format="yyyy-mm-dd") as xl:
        if layout == "large":
            closes = df.pivot_table(
                index="Date", columns="Ticker", values="Clôture", aggfunc="last"
            ).sort_index()
            volumes = df.pivot_table(
                index="Date", columns="Ticker", values="Volume", aggfunc="last"
            ).sort_index()
            closes.to_excel(xl, sheet_name="Cours")
            volumes.to_excel(xl, sheet_name="Volumes")
        else:
            df.to_excel(xl, sheet_name="Cotations", index=False)

        # Feuille de reference : une ligne par societe
        ref = (
            df.groupby(["Ticker", "Société", "Secteur"], dropna=False)
            .agg(**{
                "Première séance": ("Date", "min"),
                "Dernière séance": ("Date", "max"),
                "Séances": ("Date", "count"),
                "Dernier cours": ("Clôture", "last"),
            })
            .reset_index()
            .sort_values("Ticker")
        )
        ref.to_excel(xl, sheet_name="Sociétés", index=False)

        # Largeur des colonnes : sans cela les dates s'affichent en #####
        for name, sheet in xl.sheets.items():
            for column in sheet.columns:
                letter = column[0].column_letter
                longest = max(
                    (len(str(cell.value)) for cell in column
                     if cell.value is not None),
                    default=8,
                )
                sheet.column_dimensions[letter].width = min(max(longest + 2, 10), 32)
            sheet.freeze_panes = "B2"


async def main(args: argparse.Namespace) -> None:
    tickers = (
        [t.strip().upper() for t in args.tickers.split(",") if t.strip()]
        if args.tickers else None
    )
    start = date.fromisoformat(args.start) if args.start else None
    end = date.fromisoformat(args.end) if args.end else None

    print("\n  Extraction depuis la base...")
    df = await fetch(tickers, start, end)
    await close_db()

    if df.empty:
        print("  Aucune donnée pour ces critères.")
        return

    if len(df) > EXCEL_MAX_ROWS:
        print(f"  {len(df):,} lignes : au-delà de la limite Excel "
              f"({EXCEL_MAX_ROWS:,}).")
        print(f"  Restreindre avec --tickers ou --start.")
        return

    path = Path(args.output) if args.output else (
        DEFAULT_DIR / f"cotations_brvm_{date.today():%Y%m%d}.xlsx"
    )
    write_excel(df, path, args.format)

    print(f"\n  {len(df):,} cotations · {df['Ticker'].nunique()} titres")
    print(f"  Du {df['Date'].min():%d/%m/%Y} au {df['Date'].max():%d/%m/%Y}")
    print(f"  Disposition : {args.format}")
    print(f"\n  Fichier : {path.resolve()}")
    if args.format == "large":
        print(f"  Feuilles : Cours · Volumes · Sociétés")
    else:
        print(f"  Feuilles : Cotations · Sociétés")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Export Excel des cotations")
    parser.add_argument("--format", choices=["large", "long"], default="large",
                        help="large : une colonne par titre ; "
                             "long : une ligne par titre et par séance")
    parser.add_argument("--tickers", help="SNTS,CBIBF (tous par défaut)")
    parser.add_argument("--start", help="AAAA-MM-JJ")
    parser.add_argument("--end", help="AAAA-MM-JJ")
    parser.add_argument("--output", help="chemin du fichier .xlsx")
    asyncio.run(main(parser.parse_args()))
