"""Verifie que le calendrier des jours feries est a jour.

La BRVM publie chaque annee, vers decembre, le calendrier de l'annee
suivante sur https://www.brvm.org/fr/jours-feries

Ce script compare la page au contenu de app/services/market_calendar.py
et signale les ecarts. A lancer une fois par an, ou quand une seance
manque sans explication.

Usage :
    python scripts/check_calendar.py
    python scripts/check_calendar.py --year 2027
"""

import argparse
import re
from datetime import date

import httpx

from app.services.market_calendar import has_calendar, holidays_for

URL = "https://www.brvm.org/fr/jours-feries"
# Lignes du tableau : 07/08/2026 | Fete de l'Independance
#
# Les dates mobiles portent un marqueur (*), que la page rend parfois
# echappe en (\*) selon la conversion HTML. Le motif accepte les deux.
ROW = re.compile(
    r"(\d{2}/\d{2}/\d{4})\s*(\(\\?\*\))?\s*\|\s*([^|\n]+)"
)


def fetch_published(year: int) -> list[tuple[date, str, bool]]:
    """Jours feries publies par la BRVM pour une annee."""
    r = httpx.get(
        URL,
        headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "fr-FR"},
        timeout=30,
        follow_redirects=True,
    )
    r.raise_for_status()

    out: list[tuple[date, str, bool]] = []
    for match in ROW.finditer(r.text):
        raw_date, mobile, label = match.groups()
        try:
            d = date(*reversed([int(x) for x in raw_date.split("/")]))
        except ValueError:
            continue
        if d.year != year:
            continue
        name = re.sub(r"<[^>]+>", "", label).strip()
        out.append((d, name, bool(mobile)))
    return sorted(out)


def main(year: int) -> None:
    print(f"\n  Calendrier BRVM {year}")
    print(f"  Source : {URL}\n")

    try:
        published = fetch_published(year)
    except Exception as exc:  # noqa: BLE001
        print(f"  Page injoignable : {type(exc).__name__}: {str(exc)[:120]}")
        print(f"  Vérifier manuellement sur {URL}")
        return

    if not published:
        print(f"  Aucun jour férié trouvé pour {year} sur la page.")
        print(f"  Soit le calendrier n'est pas encore publié, soit la")
        print(f"  structure de la page a changé — vérifier manuellement.")
        return

    if not has_calendar(year):
        print(f"  L'année {year} N'EST PAS renseignée dans")
        print(f"  app/services/market_calendar.py. À ajouter :\n")
        print(f"    {year}: {{")
        for d, name, approx in published:
            print(f'        date({d.year}, {d.month}, {d.day}): '
                  f'("{name}", {approx}),')
        print(f"    }},")
        return

    local = {d: (name, approx) for d, name, approx in holidays_for(year)}
    remote = {d: (name, approx) for d, name, approx in published}

    manquants = sorted(set(remote) - set(local))
    en_trop = sorted(set(local) - set(remote))

    print(f"  {len(remote)} jours fériés publiés, "
          f"{len(local)} enregistrés localement\n")

    if not manquants and not en_trop:
        print(f"  Le calendrier local est à jour.")
    if manquants:
        print(f"  ABSENTS du fichier local :")
        for d in manquants:
            name, approx = remote[d]
            print(f'    date({d.year}, {d.month}, {d.day}): '
                  f'("{name}", {approx}),')
    if en_trop:
        print(f"\n  PRÉSENTS localement mais plus publiés :")
        for d in en_trop:
            print(f"    {d} — {local[d][0]}")
        print(f"  (une date mobile a pu être décalée par avis)")

    mobiles = [d for d, (_, approx) in remote.items() if approx]
    if mobiles:
        print(f"\n  Dates mobiles, susceptibles de glisser d'un jour :")
        for d in sorted(mobiles):
            print(f"    {d} — {remote[d][0]}")
        print(f"  La détection par comparaison les rattrape si elles bougent.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--year", type=int, default=date.today().year)
    args = parser.parse_args()
    main(args.year)
