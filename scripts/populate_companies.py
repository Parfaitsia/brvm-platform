"""Renseigne le nom complet et le secteur de chaque societe cotee.

Les societes ont ete creees automatiquement par le scraper, qui ne connait
que le ticker : la colonne `name` contient donc le ticker lui-meme et
`sector` est vide.

Ce referentiel est tenu a la main. Il ne changera qu'en cas d'introduction
en bourse, de radiation ou de changement de raison sociale.

Usage :
    python scripts/populate_companies.py
    python scripts/populate_companies.py --check    # affiche sans modifier
"""

import argparse
import asyncio

from sqlalchemy import text

from app.core.database import close_db, db_session
from app.core.logging import configure_logging

configure_logging()

# ticker -> (nom complet, secteur, pays)
COMPANIES: dict[str, tuple[str, str, str]] = {
    # --- Telecommunications ---
    "SNTS": ("Sonatel", "Télécommunications", "SN"),
    "ONTBF": ("Onatel Burkina Faso", "Télécommunications", "BF"),
    "ORAC": ("Orange Côte d'Ivoire", "Télécommunications", "CI"),
    # --- Finance ---
    "BOAB": ("Bank of Africa Bénin", "Finance", "BJ"),
    "BOABF": ("Bank of Africa Burkina Faso", "Finance", "BF"),
    "BOAC": ("Bank of Africa Côte d'Ivoire", "Finance", "CI"),
    "BOAM": ("Bank of Africa Mali", "Finance", "ML"),
    "BOAN": ("Bank of Africa Niger", "Finance", "NE"),
    "BOAS": ("Bank of Africa Sénégal", "Finance", "SN"),
    "BICB": ("Banque Internationale pour le Commerce du Bénin", "Finance", "BJ"),
    "BICC": ("BICICI", "Finance", "CI"),
    "CBIBF": ("Coris Bank International Burkina Faso", "Finance", "BF"),
    "ECOC": ("Ecobank Côte d'Ivoire", "Finance", "CI"),
    "ETIT": ("Ecobank Transnational Incorporated", "Finance", "TG"),
    "NSBC": ("NSIA Banque Côte d'Ivoire", "Finance", "CI"),
    "ORGT": ("Oragroup", "Finance", "TG"),
    "SAFC": ("Safca Côte d'Ivoire", "Finance", "CI"),
    "SGBC": ("Société Générale Côte d'Ivoire", "Finance", "CI"),
    "SIBC": ("Société Ivoirienne de Banque", "Finance", "CI"),
    # --- Agriculture ---
    "PALC": ("Palmci", "Agriculture", "CI"),
    "SCRC": ("Sucrivoire", "Agriculture", "CI"),
    "SICC": ("Sicor Côte d'Ivoire", "Agriculture", "CI"),
    "SOGC": ("SOGB Côte d'Ivoire", "Agriculture", "CI"),
    "SPHC": ("SAPH Côte d'Ivoire", "Agriculture", "CI"),
    # --- Energie ---
    "SHEC": ("Vivo Energy Côte d'Ivoire", "Énergie", "CI"),
    "TTLC": ("TotalEnergies Marketing Côte d'Ivoire", "Énergie", "CI"),
    "TTLS": ("TotalEnergies Marketing Sénégal", "Énergie", "SN"),
    # --- Services publics ---
    "CIEC": ("Compagnie Ivoirienne d'Électricité", "Services publics", "CI"),
    "SDCC": ("Sodeci", "Services publics", "CI"),
    # --- Consommation ---
    "NTLC": ("Nestlé Côte d'Ivoire", "Consommation", "CI"),
    "SLBC": ("Solibra Côte d'Ivoire", "Consommation", "CI"),
    "STBC": ("Sitab Côte d'Ivoire", "Consommation", "CI"),
    "UNLC": ("Unilever Côte d'Ivoire", "Consommation", "CI"),
    # --- Industrie ---
    "CABC": ("Sicable Côte d'Ivoire", "Industrie", "CI"),
    "FTSC": ("Filtisac Côte d'Ivoire", "Industrie", "CI"),
    "SEMC": ("Eviosys Packaging Siem Côte d'Ivoire", "Industrie", "CI"),
    "SIVC": ("Erium Côte d'Ivoire", "Industrie", "CI"),
    "SMBC": ("SMB Côte d'Ivoire", "Industrie", "CI"),
    "STAC": ("Setao Côte d'Ivoire", "Industrie", "CI"),
    "UNXC": ("Uniwax Côte d'Ivoire", "Industrie", "CI"),
    # --- Distribution ---
    "BNBC": ("Bernabé Côte d'Ivoire", "Distribution", "CI"),
    "CFAC": ("CFAO Motors Côte d'Ivoire", "Distribution", "CI"),
    "PRSC": ("Tractafric Motors Côte d'Ivoire", "Distribution", "CI"),
    # --- Transport et logistique ---
    "SDSC": ("Africa Global Logistics Côte d'Ivoire", "Transport", "CI"),
    "MOVI": ("Movis Côte d'Ivoire", "Transport", "CI"),
    # --- Services ---
    "ABJC": ("Servair Abidjan", "Services", "CI"),
    "LNBB": ("Loterie Nationale du Bénin", "Services", "BJ"),
    "NEIC": ("NEI-CEDA Côte d'Ivoire", "Services", "CI"),
}


async def main(check: bool) -> None:
    async with db_session() as session:
        rows = (
            await session.execute(
                text("SELECT ticker, name, sector FROM companies ORDER BY ticker")
            )
        ).all()

    known = set(COMPANIES)
    in_db = {r[0] for r in rows}

    missing = sorted(in_db - known)
    unused = sorted(known - in_db)

    print(f"\n  {len(rows)} societes en base, {len(COMPANIES)} au referentiel")
    if missing:
        print(f"  ABSENTES du referentiel : {missing}")
        print(f"  (elles garderont leur ticker comme nom)")
    if unused:
        print(f"  Au referentiel mais pas en base : {unused}")

    updates = [
        (t, COMPANIES[t]) for t, name, sector in rows
        if t in COMPANIES and (name != COMPANIES[t][0] or sector != COMPANIES[t][1])
    ]

    if not updates:
        print(f"\n  Rien a mettre a jour.")
        await close_db()
        return

    print(f"\n  {len(updates)} societe(s) a mettre a jour :\n")
    print(f"  {'TICKER':<8}{'NOM':<44}{'SECTEUR'}")
    print(f"  {'-'*70}")
    for ticker, (name, sector, _) in updates[:50]:
        print(f"  {ticker:<8}{name[:42]:<44}{sector}")

    if check:
        print(f"\n  MODE VERIFICATION : rien n'a ete modifie.")
        await close_db()
        return

    async with db_session() as session:
        for ticker, (name, sector, country) in updates:
            await session.execute(
                text("""
                    UPDATE companies
                    SET name = :n, sector = :s, country = :c, updated_at = NOW()
                    WHERE ticker = :t
                """),
                {"n": name, "s": sector, "c": country, "t": ticker},
            )

    print(f"\n  {len(updates)} societe(s) mises a jour.")

    async with db_session() as session:
        by_sector = (
            await session.execute(
                text("""
                    SELECT COALESCE(sector, 'non classe') AS s, COUNT(*)
                    FROM companies WHERE is_active IS TRUE
                    GROUP BY 1 ORDER BY 2 DESC
                """)
            )
        ).all()
    print(f"\n  Repartition sectorielle :")
    for sector, n in by_sector:
        print(f"    {sector:<22}{n:>3} valeur(s)")

    await close_db()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true",
                        help="Afficher sans modifier")
    args = parser.parse_args()
    asyncio.run(main(args.check))
