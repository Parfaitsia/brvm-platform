"""Verifie que le modele produit des probabilites compatibles avec le seuil.

Toute la strategie repose sur un seuil de conviction de 70 %. Un modele qui
lisse ses probabilites — une foret aleatoire par exemple — ne l'atteint
jamais et ne genere aucun signal, sans que rien ne le signale.

Ce controle doit etre lance apres tout changement de modele.

Usage :
    python scripts/check_probabilities.py
"""

from pathlib import Path

import joblib
import numpy as np
import pandas as pd

from app.ml.dataset import FEATURE_COLUMNS, HORIZONS
from app.ml.strategy import CONFIG

MODELS = Path("models")
DATASET = Path("data/ml_dataset.parquet")
THRESHOLD = CONFIG["threshold_up"]
# Seul cet horizon declenche des achats. Les autres sont informatifs :
# qu'ils n'atteignent pas le seuil n'empeche rien.
STRATEGY_HORIZON = CONFIG["horizon"]


def main() -> None:
    full = pd.read_parquet(DATASET)
    latest = (
        full.sort_values("trade_date")
        .groupby("ticker")
        .tail(1)
        .dropna(subset=FEATURE_COLUMNS)
    )
    X = latest[FEATURE_COLUMNS].astype("float32")

    print(f"\n  Seuil de conviction : {THRESHOLD:.0%}")
    print(f"  Horizon qui declenche les achats : {STRATEGY_HORIZON}")
    print(f"  Echantillon : {len(X)} tickers a la derniere seance\n")
    print(f"  {'HORIZON':<10}{'MAX':>8}{'P90':>8}{'MEDIANE':>9}"
          f"{'>= SEUIL':>10}   VERDICT")
    print(f"  {'-'*60}")

    problem = False
    for path in sorted(MODELS.glob("xgb_*.joblib")):
        horizon = path.stem.replace("xgb_", "")
        bundle = joblib.load(path)
        proba = bundle["model"].predict_proba(X)[:, 2]
        above = int((proba >= THRESHOLD).sum())

        if horizon == STRATEGY_HORIZON:
            verdict = "ok (strategie)" if above > 0 else "BLOQUANT"
            if above == 0:
                problem = True
        else:
            verdict = "informatif" if above == 0 else "informatif, ok"

        print(f"  {horizon:<10}{proba.max()*100:>7.1f}%{np.percentile(proba,90)*100:>7.1f}%"
              f"{np.median(proba)*100:>8.1f}%{above:>10}   {verdict}")

    if problem:
        print(f"\n  BLOQUANT : le modele {STRATEGY_HORIZON} ne franchit jamais")
        print(f"  le seuil. Le systeme ne produira aucun signal d'achat.")
        print(f"\n  Le seuil de {THRESHOLD:.0%} n'est pas une verite absolue :")
        print(f"  il decrit une position dans la distribution des probabilites")
        print(f"  d'un modele donne. Changer le nombre d'arbres, leur")
        print(f"  profondeur ou la regularisation deplace cette distribution.")
        print(f"\n  Recalibrer sur la meme selectivite :")
        print(f"      python scripts/calibrate_threshold.py")
    else:
        print(f"\n  Le modele {STRATEGY_HORIZON} franchit le seuil : le systeme")
        print(f"  peut generer des signaux d'achat.")
        print(f"  Les horizons 5d et 30d sont informatifs : ils alimentent le")
        print(f"  tableau de bord sans declencher d'ordre, leur niveau de")
        print(f"  probabilite est donc sans consequence.")


if __name__ == "__main__":
    main()