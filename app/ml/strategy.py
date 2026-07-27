"""Configuration FIGEE de la strategie + moteur de risque.

Cette config a ete validee par backtest walk-forward out-of-sample sur
2018-2026 (voir docs). Elle est FIGEE : ne pas l'ajuster sans relancer
une validation complete, sous peine de sur-ajustement.

Performance mesuree (a prendre avec une decote pour biais de selection :
la configuration a ete retenue apres une dizaine d'essais sur la meme
periode de test) :
    CAGR +10.5%/an, alpha +11.4 pts vs buy&hold, pire trade -35.6%

Fiabilite des signaux, moyenne des 5 folds walk-forward 2018-2026 :
    precision UP  5j : ~43%   30j : ~44%   90j : ~46%
    (le chiffre de 68% parfois cite ne vaut que pour le dernier fold,
     2024-2026, une periode franchement haussiere)
"""

from __future__ import annotations

STRATEGY_VERSION = "v1.0.0"

CONFIG: dict = {
    "horizon": "90d",          # horizon de reference pour la decision
    "horizon_days": 90,
    "threshold_up": 0.70,      # conviction minimale pour un BUY
    "holding_days": 180,       # duree de detention cible (seances)
    "stop_atr_mult": 3.0,      # distance du stop en multiples d'ATR
    "min_stop_pct": 0.30,      # plancher du stop (l'ATR BRVM est ecrase)
    "max_positions": 8,        # positions simultanees max
    "cooldown_days": 60,       # pas de re-entree apres un stop
    "fee_rate": 0.01,          # frais par transaction (SGI BRVM)
}


def compute_stop_pct(close: float, atr: float | None) -> float:
    """Distance du stop en fraction du prix.

    max(k x ATR relatif, plancher). Le plancher protege contre l'ATR
    ecrase des titres BRVM illiquides (jours sans transaction).
    """
    atr_rel = (CONFIG["stop_atr_mult"] * atr / close) if (atr and close) else 0.0
    return max(atr_rel, CONFIG["min_stop_pct"])


def compute_stop_loss(close: float, atr: float | None) -> float:
    """Niveau de stop-loss initial en FCFA."""
    return round(close * (1 - compute_stop_pct(close, atr)), 2)


def compute_position_size() -> float:
    """Fraction du portefeuille par position (equipondere)."""
    return round(1.0 / CONFIG["max_positions"], 4)


def decide_action(p_up: float, p_down: float) -> str:
    """Traduit les probabilites en action.

    BUY  : conviction UP >= seuil
    SELL : reserve aux positions detenues (gere par le stop), jamais
           emis a l'achat car la precision DOWN du modele est faible (~19%)
    HOLD : tout le reste
    """
    if p_up >= CONFIG["threshold_up"]:
        return "BUY"
    return "HOLD"


def build_rationale(
    ticker: str,
    p_up: float,
    p_down: float,
    close: float,
    stop: float,
    rsi: float | None,
    regime: str | None,
) -> str:
    """Explication lisible du signal (stockee en base)."""
    action = decide_action(p_up, p_down)
    parts = [
        f"{ticker} : modele {CONFIG['horizon']} donne {p_up:.0%} de probabilite "
        f"de hausse (> +5%) et {p_down:.0%} de baisse."
    ]
    if action == "BUY":
        parts.append(
            f"Conviction >= {CONFIG['threshold_up']:.0%} -> signal ACHAT. "
            f"Detention cible {CONFIG['holding_days']} seances, "
            f"stop initial a {stop:,.0f} FCFA "
            f"({(stop/close - 1)*100:.1f}% sous le cours de {close:,.0f})."
        )
    else:
        parts.append(
            f"Conviction sous le seuil de {CONFIG['threshold_up']:.0%} -> pas d'entree."
        )
    ctx = []
    if rsi is not None:
        ctx.append(f"RSI {rsi:.0f}")
    if regime:
        ctx.append(f"regime {regime}")
    if ctx:
        parts.append("Contexte : " + ", ".join(ctx) + ".")
    parts.append(
        "Aide a la decision, pas une recommandation d'investissement. "
        "En validation walk-forward 2018-2026, un signal UP a 90 jours s'est "
        "verifie dans environ 46% des cas en moyenne (jusqu'a 68% sur la "
        "periode haussiere 2024-2026, nettement moins en marche baissier)."
    )
    return " ".join(parts)