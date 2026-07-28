"""Charge les CSV de matieres premieres dans la table macro_indicators.

Idempotent : la contrainte unique (indicator_code, observation_date)
permet de relancer sans creer de doublons.

Usage :
    python scripts/load_commodities.py
    python scripts/load_commodities.py --check     # verifie sans ecrire
"""

import argparse
import asyncio
import csv
import json
from datetime import date
from pathlib import Path

from sqlalchemy import text

from app.core.database import close_db, db_session
from app.core.logging import configure_logging, get_logger

configure_logging()
logger = get_logger("load_commodities")

SOURCE_DIR = Path("data/commodities")

# Libelles et unites, pour que la base reste lisible sans le code
META: dict[str, tuple[str, str]] = {
    "CACAO": ("Cacao (futures)", "USD/t"),
    "CAFE": ("Cafe (futures)", "USc/lb"),
    "CAOUTCHOUC": ("Caoutchouc naturel (futures)", "USc/kg"),
    "PALM_OIL": ("Huile de palme (futures)", "USD/t"),
    "SUCRE": ("Sucre (futures)", "USc/lb"),
    "COTON": ("Coton (futures)", "USc/lb"),
    "BRENT": ("Petrole Brent", "USD/baril"),
    "WTI": ("Petrole WTI", "USD/baril"),
    "OR": ("Or", "USD/once"),
}


async def load_file(session, path: Path, dry: bool) -> dict:
    name = path.stem.upper()
    label, unit = META.get(name, (name.title(), None))

    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    if not rows:
        return {"commodity": name, "rows": 0, "inserted": 0, "skipped": 0,
                "start": "—", "end": "—"}

    inserted = 0
    skipped = 0
    for r in rows:
        close = r.get("close")
        if not close:
            skipped += 1
            continue
        try:
            value = float(close)
            # asyncpg attend un objet date, pas une chaine
            obs_date = date.fromisoformat(r["date"])
        except (ValueError, KeyError, TypeError):
            skipped += 1
            continue
        if value <= 0:
            skipped += 1
            continue

        if dry:
            inserted += 1
            continue

        meta = {
            k: r[k] for k in ("open", "high", "low", "volume")
            if r.get(k) not in (None, "", "None")
        }
        res = await session.execute(
            text("""
                INSERT INTO macro_indicators
                    (indicator_code, indicator_name, observation_date,
                     value, unit, frequency, source, metadata)
                VALUES
                    (:code, :name, :d, :val, :unit, 'DAILY', 'SIKA',
                     CAST(:meta AS jsonb))
                ON CONFLICT (indicator_code, observation_date) DO UPDATE SET
                    value = EXCLUDED.value,
                    metadata = EXCLUDED.metadata
                RETURNING id
            """),
            {
                "code": name, "name": label, "d": obs_date,
                "val": value, "unit": unit, "meta": json.dumps(meta),
            },
        )
        if res.scalar() is not None:
            inserted += 1

    dates = sorted(r["date"] for r in rows if r.get("date"))
    if skipped:
        logger.warning("rows_skipped", commodity=name, skipped=skipped)
    return {
        "commodity": name, "rows": len(rows), "inserted": inserted,
        "skipped": skipped,
        "start": dates[0] if dates else "—",
        "end": dates[-1] if dates else "—",
    }


async def main(dry: bool) -> None:
    if not SOURCE_DIR.exists():
        print(f"Dossier introuvable : {SOURCE_DIR}")
        print("Lancer d'abord : python scripts/download_commodities.py --start 2015-01 --end 2026-07")
        return

    files = sorted(SOURCE_DIR.glob("*.csv"))
    if not files:
        print(f"Aucun CSV dans {SOURCE_DIR}")
        return

    print(f"\n{len(files)} fichier(s) a charger"
          f"{' (mode verification)' if dry else ''}\n")
    results = []
    async with db_session() as session:
        for path in files:
            res = await load_file(session, path, dry)
            results.append(res)
            warn = f"  ({res['skipped']} ignorees)" if res.get("skipped") else ""
            print(f"  {res['commodity']:<12} {res['rows']:>6} lignes  "
                  f"{res['start']} -> {res['end']}{warn}")

    print(f"\n  {'-'*56}")
    print(f"  Total : {sum(r['rows'] for r in results):,} observations")
    if not dry:
        print(f"  Enregistrees : {sum(r['inserted'] for r in results):,}")
        print("\n  Verifier :")
        print('  docker compose exec postgres psql -U brvm -d brvm -c '
              '"SELECT indicator_code, COUNT(*), MIN(observation_date), '
              'MAX(observation_date) FROM macro_indicators GROUP BY 1 ORDER BY 1;"')
    else:
        print("  MODE VERIFICATION : rien n'a ete ecrit.")

    await close_db()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true",
                        help="Verifier les fichiers sans ecrire en base")
    args = parser.parse_args()
    asyncio.run(main(args.check))