"""Optimise le swing trading SANS regarder l'avenir.

PROTOCOLE
---------
L'optimisation classique choisit les parametres qui maximisent le resultat
sur toute la periode. C'est une illusion : avec assez d'essais on trouve
toujours une combinaison qui brille sur un echantillon donne.

Ici, les parametres de chaque periode de test sont choisis d'apres les
donnees ANTERIEURES uniquement :

    fenetre 1 : parametres choisis sur 2018-2020, appliques a 2021
    fenetre 2 : parametres choisis sur 2018-2021, appliques a 2022
    fenetre 3 : parametres choisis sur 2018-2022, appliques a 2023
    ...

Le resultat cumule est ce qu'on aurait REELLEMENT obtenu en pratique.
Il sera moins flatteur qu'une optimisation classique : c'est l'objectif.

Le rapport indique combien de combinaisons ont ete testees. Plus le nombre
est eleve, plus le meilleur score doit au hasard.

Usage :
    python scripts/optimize_swing.py
    python scripts/optimize_swing.py --folds 4
"""

import argparse
import itertools
from pathlib import Path

import numpy as np
import pandas as pd

from app.ml.backtest import (
    BacktestParams,
    compute_metrics,
    simulate_portfolio,
)
from app.ml.strategy import CONFIG
from app.services.alt_strategies import swing_candidates

DATASET = Path("data/ml_dataset.parquet")

# Grille de recherche. Volontairement restreinte : chaque parametre
# supplementaire multiplie le risque de trouver une combinaison chanceuse.
GRID = {
    "fast": [20, 50, 100],           # moyenne de tendance
    "pullback": [40.0, 45.0, 50.0],  # seuil RSI du repli
    "max_age": [10, 15, 25],         # anciennete maximale du repli
}

MIN_TRAIN_YEARS = 3.0    # historique minimal avant la premiere optimisation
MIN_TRADES = 5           # en deca, le resultat d'une fenetre n'est pas fiable


def build_params() -> BacktestParams:
    return BacktestParams(
        threshold_up=0.0,
        holding_days=CONFIG["holding_days"],
        fee_rate=CONFIG["fee_rate"],
        max_positions=CONFIG["max_positions"],
        stop_mode="trailing",
        stop_atr_mult=CONFIG["stop_atr_mult"],
        min_stop_pct=CONFIG["min_stop_pct"],
        cooldown_days=CONFIG["cooldown_days"],
        exit_mode=CONFIG.get("exit_mode", "ratchet"),
    )


def evaluate(candidates, prices, atr, params, start, end) -> dict | None:
    """Simule sur une periode bornee."""
    if candidates.empty:
        return None
    window = candidates[
        (candidates["trade_date"] >= start) & (candidates["trade_date"] < end)
    ]
    if window.empty:
        return None
    trades, equity, _ = simulate_portfolio(window, prices, params, atr=atr)
    if len(trades) < MIN_TRADES:
        return None
    return compute_metrics(
        trades, equity, params, prices,
        min(t.entry_date for t in trades),
        max(t.exit_date for t in trades),
    )


def main(folds: int) -> None:
    full = pd.read_parquet(DATASET)
    full["trade_date"] = pd.to_datetime(full["trade_date"])
    prices = full[["ticker", "trade_date", "close"]].copy()
    atr = full[["ticker", "trade_date", "atr_14"]].copy() \
        if "atr_14" in full.columns else None
    params = build_params()

    combos = list(itertools.product(*GRID.values()))
    keys = list(GRID)
    print(f"\n  {len(combos)} combinaisons x {folds} fenetres")
    print(f"  Grille : " + ", ".join(f"{k}={v}" for k, v in GRID.items()))

    # Les candidats de chaque combinaison sont calcules une seule fois :
    # ils sont deterministes et causals, donc reutilisables par fenetre.
    print(f"\n  Calcul des signaux pour chaque combinaison...")
    all_candidates = {}
    for combo in combos:
        cfg = dict(zip(keys, combo))
        all_candidates[combo] = swing_candidates(
            prices,
            fast=cfg["fast"],
            pullback=cfg["pullback"],
            max_age=cfg["max_age"],
        )
    print(f"    {sum(len(c) for c in all_candidates.values()):,} signaux au total")

    d_min = prices["trade_date"].min()
    d_max = prices["trade_date"].max()
    first_test = d_min + pd.Timedelta(days=int(MIN_TRAIN_YEARS * 365))
    span = (d_max - first_test).days // folds

    print(f"\n  {'FENETRE':<24}{'PARAMETRES CHOISIS':<28}{'TEST':>9}"
          f"{'REFERENCE':>11}")
    print(f"  {'-'*72}")

    chosen, tested_cagr, ref_cagr = [], [], []

    for k in range(folds):
        train_end = first_test + pd.Timedelta(days=k * span)
        test_start = train_end
        test_end = test_start + pd.Timedelta(days=span)

        # --- Choix des parametres sur le PASSE uniquement ---
        best, best_score = None, -99.0
        for combo in combos:
            m = evaluate(all_candidates[combo], prices, atr, params,
                         d_min, train_end)
            if m and m["cagr"] > best_score:
                best_score, best = m["cagr"], combo

        if best is None:
            print(f"  fold {k}: pas assez de donnees d'entrainement")
            continue

        # --- Application a la periode SUIVANTE ---
        m_test = evaluate(all_candidates[best], prices, atr, params,
                          test_start, test_end)
        # Reference : les parametres canoniques, jamais ajustes
        canon = (50, 45.0, 15)
        m_ref = evaluate(all_candidates.get(canon, all_candidates[combos[0]]),
                         prices, atr, params, test_start, test_end)

        cfg = dict(zip(keys, best))
        label = f"SMA{cfg['fast']}, RSI<{cfg['pullback']:.0f}"
        test_txt = f"{m_test['cagr']*100:>8.1f}%" if m_test else "     n/a"
        ref_txt = f"{m_ref['cagr']*100:>10.1f}%" if m_ref else "       n/a"
        print(f"  {test_start.date()} -> {test_end.date():<10}"
              f"{label:<28}{test_txt}{ref_txt}")

        chosen.append(best)
        if m_test:
            tested_cagr.append(m_test["cagr"])
        if m_ref:
            ref_cagr.append(m_ref["cagr"])

    # --- Synthese ---
    print(f"\n{'='*72}")
    print(f"  RESULTAT")
    print(f"{'='*72}")
    if tested_cagr:
        print(f"  Swing optimise en walk-forward : {np.mean(tested_cagr)*100:>6.1f}%/an")
    if ref_cagr:
        print(f"  Swing canonique (non ajuste)   : {np.mean(ref_cagr)*100:>6.1f}%/an")
    if tested_cagr and ref_cagr:
        gap = (np.mean(tested_cagr) - np.mean(ref_cagr)) * 100
        print(f"  Ecart                          : {gap:>+6.1f} points")

    # Stabilite des parametres retenus
    print(f"\n  PARAMETRES RETENUS PAR FENETRE")
    print(f"  {'-'*68}")
    for i, combo in enumerate(chosen):
        cfg = dict(zip(keys, combo))
        print(f"    fenetre {i} : " + ", ".join(f"{k}={v}" for k, v in cfg.items()))

    if len(set(chosen)) == 1:
        print(f"\n  Les memes parametres sont retenus a chaque fenetre : le")
        print(f"  reglage est STABLE, ce qui est bon signe.")
    else:
        print(f"\n  Les parametres CHANGENT d'une fenetre a l'autre "
              f"({len(set(chosen))} combinaisons differentes).")
        print(f"  C'est un mauvais signe : le meilleur reglage depend de la")
        print(f"  periode, donc rien ne garantit qu'il tiendra demain.")

    print(f"\n  LECTURE")
    print(f"  {'-'*68}")
    print(f"  {len(combos)} combinaisons ont ete testees a chaque fenetre.")
    print(f"  Ce chiffre compte : plus on en essaie, plus le meilleur score")
    print(f"  doit au hasard plutot qu'a une qualite reelle.")
    if tested_cagr and ref_cagr and np.mean(tested_cagr) <= np.mean(ref_cagr):
        print(f"\n  L'optimisation ne fait PAS mieux que les parametres des")
        print(f"  manuels. C'est un resultat frequent et instructif : le")
        print(f"  reglage optimal du passe ne l'est plus dans le futur.")
        print(f"  Conserver la version canonique.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--folds", type=int, default=4)
    args = parser.parse_args()
    main(args.folds)
