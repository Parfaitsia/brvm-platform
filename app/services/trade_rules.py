"""Regles d'entree et de sortie, expliquees pour chaque strategie.

OBJET
-----
Le tableau de bord affiche des signaux avec un cours et un stop, mais ne
dit ni QUAND acheter, ni QUAND vendre, ni POURQUOI ce moment. Ce module
fournit ces trois elements.

CE QU'ON PEUT DIRE
------------------
- le moment d'achat : regle d'execution identique pour tout le systeme ;
- les conditions de sortie : stop a cliquet ou echeance ;
- ce qui declenche le signal, propre a chaque strategie.

CE QU'ON NE PEUT PAS DIRE
-------------------------
Un prix cible ou une date de vente. La strategie n'a deliberement pas
d'objectif de gain : teste sur les cinq approches, il coute de 1 a 4 points
de rendement annuel en tronquant les gros gagnants dont depend toute la
performance. La sortie depend du chemin des prix, elle ne se predit pas.
"""

from __future__ import annotations

from app.ml.strategy import CONFIG, RATCHET_LEVELS

HORIZON_DAYS = CONFIG["holding_days"]
BASE_STOP = CONFIG["min_stop_pct"]


# ---------------------------------------------------------------------------
# Ce qui declenche un signal, par strategie
# ---------------------------------------------------------------------------
ENTRY_RULES: dict[str, dict] = {
    "ml": {
        "declencheur": "Le modèle 90 jours dépasse le seuil de conviction.",
        "quoi_regarder": (
            "Le pourcentage est une probabilité estimée à partir de 15 "
            "indicateurs techniques. Plus il est élevé, plus le modèle est "
            "confiant — mais il se vérifie environ une fois sur deux."
        ),
    },
    "momentum": {
        "declencheur": (
            "Le titre figure parmi les plus performants des 6 derniers mois, "
            "à la révision trimestrielle."
        ),
        "quoi_regarder": (
            "Le classement est revu tous les trois mois. Entre deux "
            "révisions, la sélection ne change pas."
        ),
    },
    "tortues": {
        "declencheur": (
            "Le cours franchit son plus haut des 55 dernières séances."
        ),
        "quoi_regarder": (
            "C'est un signal de cassure : on achète la force, en pariant que "
            "la tendance se poursuit. Le pourcentage mesure l'ampleur du "
            "franchissement."
        ),
    },
    "swing": {
        "declencheur": (
            "Après un repli, le RSI remonte au-dessus de 45 alors que le "
            "titre reste en tendance haussière."
        ),
        "quoi_regarder": (
            "C'est l'inverse d'une cassure : on achète pendant la "
            "respiration, à un cours plus bas. Le pourcentage mesure la "
            "profondeur du repli."
        ),
    },
    "aveugle": {
        "declencheur": (
            "Le titre figure parmi les plus échangés, sans aucune prédiction."
        ),
        "quoi_regarder": (
            "Aucune analyse : c'est le témoin qui mesure ce que les autres "
            "stratégies apportent par rapport au hasard."
        ),
    },
}

DEFAULT_ENTRY = {
    "declencheur": "Signal émis par la stratégie.",
    "quoi_regarder": "",
}


def entry_timing() -> dict:
    """Quand executer un signal. Regle commune a tout le systeme."""
    return {
        "quand": "À la séance suivante",
        "detail": (
            "Les signaux sont calculés après la clôture, sur les cours du "
            "jour. L'achat se fait donc au cours de la séance suivante — "
            "acheter au cours du jour du signal supposerait de connaître "
            "la clôture avant qu'elle n'ait lieu."
        ),
        "rappel": (
            "La BRVM cote de 9h30 à 15h00, les cours sont publiés vers 15h15."
        ),
    }


def exit_rules(entry_price: float | None = None) -> dict:
    """Conditions de sortie, avec les paliers du stop a cliquet."""
    paliers = []
    seuils = sorted(RATCHET_LEVELS, key=lambda x: x[0])
    prev = 0.0
    for gain, distance in seuils:
        paliers.append({
            "gain_min": prev,
            "gain_max": gain,
            "distance": BASE_STOP if prev == 0.0 else _distance_for(prev),
        })
        prev = gain
    paliers.append({
        "gain_min": prev, "gain_max": None,
        "distance": min(d for _, d in seuils),
    })

    detail = []
    for p in paliers:
        borne = (f"moins de +{p['gain_max']:.0%}" if p["gain_max"] is not None
                 and p["gain_min"] == 0.0
                 else f"+{p['gain_min']:.0%} et plus" if p["gain_max"] is None
                 else f"+{p['gain_min']:.0%} à +{p['gain_max']:.0%}")
        verrou = (1 + p["gain_min"]) * (1 - p["distance"]) - 1
        detail.append({
            "gain": borne,
            "distance": p["distance"],
            "gain_verrouille": round(verrou, 4),
        })

    return {
        "declencheurs": [
            {
                "type": "stop",
                "titre": "Le stop est touché",
                "detail": (
                    "Le stop suit le plus haut cours atteint depuis l'achat "
                    "et ne redescend jamais. Sa distance se resserre à mesure "
                    "des gains : au-delà de +30 % de gain, la position ne peut "
                    "plus finir en perte."
                ),
            },
            {
                "type": "horizon",
                "titre": f"L'échéance de {HORIZON_DAYS} séances arrive",
                "detail": (
                    f"Environ neuf mois. Si le titre n'a ni progressé ni "
                    f"déclenché le stop, on libère le capital."
                ),
            },
        ],
        "paliers": detail,
        "pas_de_cible": (
            "Aucun objectif de gain n'est fixé. Testé sur les cinq "
            "stratégies, il coûte de 1 à 4 points de rendement annuel : il "
            "tronque les gros gagnants dont dépend toute la performance."
        ),
        "signal_disparu": (
            "Un signal qui disparaît ne déclenche PAS de vente. Le modèle "
            "évalue une entrée, pas une sortie — sa précision sur les baisses "
            "est trop faible (~19 %) pour fonder une décision de vente."
        ),
    }


def _distance_for(gain: float) -> float:
    """Distance du stop pour un gain donne."""
    for seuil, distance in RATCHET_LEVELS:
        if gain >= seuil:
            return distance
    return BASE_STOP


def stop_level(entry_price: float, highest: float | None = None) -> dict:
    """Niveau de stop courant et gain verrouille."""
    peak = max(entry_price, highest or entry_price)
    gain = peak / entry_price - 1
    distance = _distance_for(gain)
    level = peak * (1 - distance)
    return {
        "niveau": round(level, 2),
        "distance": distance,
        "gain_atteint": round(gain, 4),
        "gain_verrouille": round(level / entry_price - 1, 4),
    }


def rules_for(strategy: str, entry_price: float | None = None) -> dict:
    """Ensemble des regles a afficher pour une strategie."""
    entry = ENTRY_RULES.get(strategy, DEFAULT_ENTRY)
    return {
        "strategy": strategy,
        "entree": {**entry, "execution": entry_timing()},
        "sortie": exit_rules(entry_price),
    }
