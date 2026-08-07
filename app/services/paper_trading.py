"""Portefeuille papier : suit les signaux sans engager d'argent reel.

Applique la strategie figee (app/ml/strategy.py) :
- entree a la seance SUIVANT le signal (le signal est calcule apres cloture)
- stop trailing : plus_haut_cloture_depuis_entree x (1 - stop_pct)
- sortie a l'echeance (180 seances) si le stop n'a pas ete touche
- frais de 1% a l'achat et a la vente
- 8 positions maximum, une seule par titre, cooldown de 60 seances apres un stop

Les fonctions de calcul sont pures et testables ; les acces base sont
isoles dans le script scripts/run_paper_portfolio.py.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from app.ml.strategy import CONFIG, compute_stop_pct

DEFAULT_USER_ID = 1

# Plusieurs portefeuilles peuvent tourner en parallele sur les memes signaux.
# Chacun a son capital et son nombre de lignes : cela permet de comparer
# l'effet de la taille du portefeuille sur la meme strategie.
PROFILES: dict[str, dict] = {
    "demo": {
        "name": "Paper trading v1",
        "capital": 10_000_000,
        "max_positions": 8,
        "model_version": None,       # None : les signaux du modele ML
        "description": "Reference : capital large, 8 lignes (config du backtest).",
    },
    "reel": {
        "name": "Portefeuille 500k",
        "capital": 500_000,
        "max_positions": 5,
        "model_version": None,
        "description": (
            "Capital reel envisage : 500 000 FCFA sur 5 lignes de 100 000. "
            "Moins de lignes pour limiter la perte a l'arrondi entier."
        ),
    },
    # ------------------------------------------------------------------
    # Strategies de comparaison.
    #
    # Elles suivent leurs propres signaux (model_version ALT-*) avec le
    # MEME capital et le meme nombre de lignes que le portefeuille reel,
    # pour que la comparaison porte sur la selection et rien d'autre.
    #
    # Raison d'etre : le backtest place le ML devant (11,4 %/an contre
    # 6,0 % pour les Tortues), mais il a ete optimise sur cette periode
    # alors que les alternatives ne l'ont pas ete. A partir d'aujourd'hui
    # aucune n'a d'avantage informationnel.
    # ------------------------------------------------------------------
    "momentum": {
        "name": "Comparaison — Momentum",
        "capital": 500_000,
        "max_positions": 5,
        "model_version": "ALT-momentum",
        "description": (
            "Momentum croise 6 mois, revision trimestrielle. "
            "Jegadeesh & Titman 1993."
        ),
    },
    "tortues": {
        "name": "Comparaison — Tortues",
        "capital": 500_000,
        "max_positions": 5,
        "model_version": "ALT-tortues",
        "description": (
            "Cassure du plus haut sur 55 jours. "
            "Dennis & Eckhardt 1983, systeme 2."
        ),
    },
    "swing": {
        "name": "Comparaison — Swing",
        "capital": 500_000,
        "max_positions": 5,
        "model_version": "ALT-swing",
        "description": (
            "Entree sur repli en tendance haussiere (SMA 50/200, RSI 14 "
            "sous 45 puis remontee). Parametres canoniques NON ajustes : "
            "l'optimisation walk-forward les a rendus moins bons "
            "(12,8 %/an contre 14,6 %), avec des reglages differents a "
            "chaque fenetre — signe qu'elle captait le bruit."
        ),
    },
    "aveugle": {
        "name": "Comparaison — Aveugle",
        "capital": 500_000,
        "max_positions": 5,
        "model_version": "ALT-aveugle",
        "description": (
            "Les titres les plus liquides, sans aucune prediction. "
            "Temoin : mesure ce que le modele apporte reellement."
        ),
    },
}

# Profils suivant le modele ML, par opposition aux strategies de comparaison
ML_PROFILES = ("demo", "reel")

DEFAULT_PROFILE = "reel"

# Retrocompatibilite
PORTFOLIO_NAME = PROFILES["demo"]["name"]
DEFAULT_CAPITAL = PROFILES["demo"]["capital"]


@dataclass
class ExitDecision:
    should_close: bool
    reason: str  # 'stop' | 'horizon' | ''
    exit_price: float | None = None
    exit_date: date | None = None


def trailing_stop_level(
    entry_price: float,
    highest_close: float,
    atr_at_entry: float | None,
) -> float:
    """Niveau de stop courant.

    Le stop suit le plus haut atteint depuis l'entree, jamais l'inverse.
    La distance vaut max(3 x ATR relatif, plancher 30%) — le plancher
    protege contre l'ATR ecrase des titres BRVM peu liquides.
    """
    pct = compute_stop_pct(entry_price, atr_at_entry)
    return round(max(entry_price, highest_close) * (1 - pct), 2)


def evaluate_exit(
    sessions: list[tuple[date, float]],
    entry_price: float,
    atr_at_entry: float | None,
    holding_days: int = CONFIG["holding_days"],
) -> ExitDecision:
    """Rejoue les seances depuis l'entree et decide s'il faut sortir.

    Args:
        sessions: [(date, close), ...] APRES l'entree, ordre chronologique.
        entry_price: prix d'achat effectif.
        atr_at_entry: ATR au moment du signal (peut etre None).
        holding_days: duree de detention cible en seances.
    """
    highest = entry_price
    for i, (d, close) in enumerate(sessions, start=1):
        highest = max(highest, close)
        stop = trailing_stop_level(entry_price, highest, atr_at_entry)
        if close < stop:
            return ExitDecision(True, "stop", close, d)
        if i >= holding_days:
            return ExitDecision(True, "horizon", close, d)
    return ExitDecision(False, "")


def position_quantity(capital: float, price: float, max_positions: int) -> int:
    """Nombre de titres achetables pour une position equiponderee.

    Arrondi a l'entier inferieur : on n'achete pas de fraction d'action.
    """
    if price <= 0:
        return 0
    budget = capital / max_positions
    return int(budget // price)


def entry_cost(quantity: int, price: float, fee_rate: float) -> float:
    """Decaissement total a l'achat, frais inclus."""
    return quantity * price * (1 + fee_rate)


def exit_proceeds(quantity: int, price: float, fee_rate: float) -> float:
    """Encaissement net a la vente, frais deduits."""
    return quantity * price * (1 - fee_rate)


def realized_pnl(
    quantity: int,
    entry_price: float,
    exit_price: float,
    fee_rate: float,
) -> float:
    """Resultat net de la position, frais des deux cotes inclus."""
    return exit_proceeds(quantity, exit_price, fee_rate) - entry_cost(
        quantity, entry_price, fee_rate
    )


def total_fees(
    quantity: int, entry_price: float, exit_price: float | None, fee_rate: float
) -> float:
    """Frais cumules (achat, et vente si la position est fermee)."""
    fees = quantity * entry_price * fee_rate
    if exit_price is not None:
        fees += quantity * exit_price * fee_rate
    return round(fees, 2)


def unrealized_pnl(
    quantity: int, entry_price: float, current_price: float, fee_rate: float
) -> float:
    """Plus/moins-value latente, en supposant une vente au cours actuel."""
    return exit_proceeds(quantity, current_price, fee_rate) - entry_cost(
        quantity, entry_price, fee_rate
    )