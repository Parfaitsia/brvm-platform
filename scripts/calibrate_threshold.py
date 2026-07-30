"""Recalibre le seuil de conviction apres un changement de modele.

POURQUOI
--------
Le seuil de 70 % n'a rien d'universel : il decrit une position dans la
distribution des probabilites d'UN modele donne. Modifier la profondeur des
arbres, leur nombre ou la regularisation deplace cette distribution et rend
le seuil caduc — parfois au point qu'aucun signal ne soit plus emis.

Ce qui doit rester constant d'un modele a l'autre, c'est la SELECTIVITE :
la part des occasions retenues. L'ancien modele retenait 4,8 % des
predictions (3 016 sur 62 989). On cherche donc le seuil qui retient la
meme proportion avec le modele courant.

METHODE
-------
Les probabilites sont produites en walk-forward, hors echantillon : le
seuil est calibre sur des predictions que le modele n'a jamais vues a
l'entrainement, comme en production.

Usage :
    python scripts/calibrate_threshold.py
    python scripts/calibrate_threshold.py --selectivity 0.048
"""

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from app.ml.dataset import FEATURE_COLUMNS, HORIZONS
from app.ml.strategy import CONFIG
from app.ml.training import train_xgb, walk_forward_splits

DATASET = Path("data/ml_dataset.parquet")

# Selectivite de reference : part des predictions retenues par l'ancien
# modele au seuil de 70 % (3 016 signaux sur 62 989 predictions).
REFERENCE_SELECTIVITY = 0.048


def collect_oos_probabilities(X, y, meta, horizon: str, folds: int) -> np.ndarray:
    """Probabilites de la classe GAGNANT, hors echantillon."""
    embargo = HORIZONS[horizon]["days"]
    out = []
    for k, train_mask, test_mask, info in walk_forward_splits(
        meta["trade_date"], n_folds=folds, embargo_days=embargo
    ):
        model = train_xgb(X[train_mask], y[train_mask])
        proba = model.predict_proba(X[test_mask])[:, 2]
        out.append(proba)
        print(f"    fold {k} ({info['test_start']} -> {info['test_end']}) : "
              f"{len(proba):,} predictions, max {proba.max()*100:.1f} %")
    return np.concatenate(out)


def main(selectivity: float, folds: int) -> None:
    full = pd.read_parquet(DATASET)
    full["trade_date"] = pd.to_datetime(full["trade_date"])

    print(f"\n  Selectivite visee : {selectivity:.1%} des predictions")
    print(f"  (soit la proportion retenue par l'ancien modele au seuil "
          f"de {CONFIG['threshold_up']:.0%})\n")

    results = {}
    for horizon in HORIZONS:
        label_col = f"label_{horizon}"
        mask = (full[label_col] >= 0) & full[FEATURE_COLUMNS].notna().all(axis=1)
        subset = full[mask]

        print(f"  Horizon {horizon} — {len(subset):,} lignes")
        proba = collect_oos_probabilities(
            subset[FEATURE_COLUMNS].astype("float32"),
            subset[label_col].astype("int8"),
            subset[["trade_date"]],
            horizon, folds,
        )
        new_threshold = float(np.quantile(proba, 1 - selectivity))
        results[horizon] = {
            "threshold": new_threshold,
            "max": float(proba.max()),
            "p95": float(np.quantile(proba, 0.95)),
            "median": float(np.median(proba)),
            "n_above": int((proba >= new_threshold).sum()),
            "n_total": len(proba),
            "n_above_old": int((proba >= CONFIG["threshold_up"]).sum()),
        }
        print()

    print(f"{'='*74}")
    print(f"  SEUILS RECALIBRES")
    print(f"{'='*74}")
    print(f"  {'HORIZON':<10}{'MAX':>8}{'MEDIANE':>9}{'SEUIL':>9}"
          f"{'RETENUS':>10}{'AU SEUIL 70 %':>16}")
    print(f"  {'-'*70}")
    for horizon, r in results.items():
        print(f"  {horizon:<10}{r['max']*100:>7.1f}%{r['median']*100:>8.1f}%"
              f"{r['threshold']*100:>8.1f}%{r['n_above']:>10,}"
              f"{r['n_above_old']:>16,}")

    ref = CONFIG["horizon"]
    new_t = results[ref]["threshold"]
    print(f"\n  A REPORTER dans app/ml/strategy.py :")
    print(f'      "threshold_up": {new_t:.3f},   # au lieu de '
          f'{CONFIG["threshold_up"]:.2f}')
    print(f"\n  Ce seuil retient {results[ref]['n_above']:,} occasions sur "
          f"{results[ref]['n_total']:,},")
    print(f"  soit la meme selectivite qu'auparavant.")

    print(f"\n  ENSUITE, IMPERATIVEMENT :")
    print(f"    1. modifier le seuil dans strategy.py ;")
    print(f"    2. relancer le backtest pour revalider la strategie ;")
    print(f"       python scripts/run_backtest.py --min-stop 0.30 "
          f"--threshold {new_t:.2f} --exit-mode ratchet")
    print(f"    3. verifier que des signaux sont bien emis ;")
    print(f"       python scripts/check_probabilities.py")
    print(f"\n  Un seuil recalibre ne garantit PAS la meme performance : la")
    print(f"  strategie doit etre revalidee avec le couple modele/seuil.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--selectivity", type=float,
                        default=REFERENCE_SELECTIVITY,
                        help="part des predictions a retenir (0.048 par defaut)")
    parser.add_argument("--folds", type=int, default=5)
    args = parser.parse_args()
    main(args.selectivity, args.folds)
