"""Entraine et evalue le modele baseline en walk-forward sur le dataset.

Usage :
    python scripts\\train_baseline.py                  # horizon 5d
    python scripts\\train_baseline.py --horizon 30d
    python scripts\\train_baseline.py --horizon 90d
"""

import argparse
from pathlib import Path

import pandas as pd

from app.ml.dataset import FEATURE_COLUMNS, HORIZONS
from app.ml.training import evaluate_walk_forward, print_report

DATASET = Path("data/ml_dataset.parquet")


def main(horizon: str, n_folds: int) -> None:
    if not DATASET.exists():
        print(f"Dataset introuvable : {DATASET}")
        print("Lance d'abord : python scripts\\build_dataset.py")
        return

    full = pd.read_parquet(DATASET)
    print(f"Dataset charge : {len(full):,} lignes, {full['ticker'].nunique()} tickers")

    label_col = f"label_{horizon}"
    mask = (full[label_col] >= 0) & full[FEATURE_COLUMNS].notna().all(axis=1)
    subset = full[mask]

    X = subset[FEATURE_COLUMNS].astype("float32")
    y = subset[label_col].astype("int8")
    meta = subset[["ticker", "trade_date", f"future_return_{horizon}"]].copy()

    print(f"Apres filtrage : {len(X):,} lignes utilisables pour l'horizon {horizon}")

    results, importances = evaluate_walk_forward(
        X, y, meta, horizon=horizon, n_folds=n_folds
    )
    print_report(results, importances, horizon)

    print("\n  COMMENT LIRE CE RAPPORT :")
    print("  - Acc = precision brute ; Baseline = predire toujours la classe majoritaire")
    print("  - Le modele n'a de valeur que si Acc > Baseline de façon consistante (+)")
    print("  - BalAcc = precision equilibree entre les 3 classes (plus exigeante)")
    print("  - La precision UP est la plus importante pour un signal d'ACHAT fiable")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--horizon", default="5d", choices=list(HORIZONS.keys()))
    parser.add_argument("--folds", type=int, default=5)
    args = parser.parse_args()
    main(args.horizon, args.folds)
