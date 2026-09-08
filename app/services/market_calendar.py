"""Calendrier officiel des jours feries de la BRVM.

SOURCE : https://www.brvm.org/fr/jours-feries

Bien plus fiable que la detection apres coup. Jusqu'ici le systeme
reperait un jour ferie en constatant que la seance reproduisait la
precedente — ce qui supposait de l'avoir deja enregistree, puis de la
supprimer. Le 7 aout 2026 a ete supprime trois fois et est revenu trois
fois via le rattrapage historique.

POURQUOI UN CALENDRIER TENU A LA MAIN
-------------------------------------
La BRVM couvre huit pays de l'UEMOA et ne ferme pas pour tous les feries
nationaux : impossible de deduire ses seances des calendriers des Etats.
Seul le calendrier qu'elle publie fait foi.

Les fetes musulmanes (Ramadan, Tabaski, Maouloud) sont mobiles a un jour
pres, fixees par observation lunaire et annoncees par avis. Elles sont
marquees `approximatif=True` : la detection par comparaison reste utile
en complement pour ces dates-la.

MISE A JOUR
-----------
Chaque annee en decembre, la BRVM publie le calendrier de l'annee
suivante. Verifier avec :
    python scripts/check_calendar.py
"""

from __future__ import annotations

from datetime import date

# annee -> {date: (libelle, approximatif)}
HOLIDAYS: dict[int, dict[date, tuple[str, bool]]] = {
    2026: {
        date(2026, 1, 1): ("Fête du Jour de l'an", False),
        date(2026, 3, 17): ("Lendemain de la nuit du destin", False),
        date(2026, 3, 20): ("Fête du Ramadan", True),
        date(2026, 4, 6): ("Lundi de Pâques", False),
        date(2026, 5, 1): ("Fête du Travail", False),
        date(2026, 5, 14): ("Jour de l'Ascension", False),
        date(2026, 5, 25): ("Lundi de Pentecôte", False),
        date(2026, 5, 27): ("Fête de Tabaski", True),
        date(2026, 8, 7): ("Fête de l'Indépendance de Côte d'Ivoire", False),
        #date(2026, 8, 26): ("Fête de Maouloud", True),
        date(2026, 12, 25): ("Lendemain de la Noël", False),
    },
}


def is_holiday(day: date) -> bool:
    """La BRVM est-elle fermee ce jour-la pour cause de jour ferie ?"""
    return day in HOLIDAYS.get(day.year, {})


def holiday_name(day: date) -> str | None:
    """Libelle du jour ferie, ou None."""
    entry = HOLIDAYS.get(day.year, {}).get(day)
    return entry[0] if entry else None


def is_approximate(day: date) -> bool:
    """La date est-elle mobile (fete musulmane) ?

    Ces dates peuvent glisser d'un jour : le calendrier seul ne suffit
    pas, la detection par comparaison reste necessaire.
    """
    entry = HOLIDAYS.get(day.year, {}).get(day)
    return entry[1] if entry else False


def is_trading_day(day: date) -> bool:
    """Seance de cotation : ni week-end, ni jour ferie."""
    return day.weekday() < 5 and not is_holiday(day)


def has_calendar(year: int) -> bool:
    """Le calendrier de cette annee est-il renseigne ?"""
    return year in HOLIDAYS


def holidays_for(year: int) -> list[tuple[date, str, bool]]:
    """Jours feries d'une annee, tries."""
    return [
        (d, name, approx)
        for d, (name, approx) in sorted(HOLIDAYS.get(year, {}).items())
    ]


def trading_days_between(start: date, end: date) -> list[date]:
    """Seances de cotation entre deux dates, bornes incluses."""
    from datetime import timedelta

    out: list[date] = []
    current = start
    while current <= end:
        if is_trading_day(current):
            out.append(current)
        current += timedelta(days=1)
    return out
