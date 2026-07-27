"""Re-entraine les modeles sur les donnees les plus recentes.

A lancer environ une fois par mois. Le script :
1. reconstruit le dataset depuis la base
2. evalue le candidat en walk-forward (out-of-sample)
3. compare a la performance de reference du modele en place
4. archive les anciens modeles puis deploie, SAUF si le candidat est
   nettement moins bon (garde-fou champion/challenger)

Usage :
    python scripts/retrain_models.py
    python scripts/retrain_models.py --dry-run     # evalue sans deployer
    python scripts/retrain_models.py --force       # deploie meme si degrade
"""

import argparse
import json
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

from app.ml.dataset import FEATURE_COLUMNS, HORIZONS
from app.ml.training import evaluate_walk_forward, train_xgb

DATASET = Path("data/ml_dataset.parquet")
MODELS = Path("models")
ARCHIVE = MODELS / "archive"
BASELINE_FILE = MODELS / "baseline_metrics.json"

# Tolerance : on accepte une legere degradation (bruit statistique), pas plus.
MAX_ACCURACY_DROP = 0.02  # 2 points de pourcentage


def rebuild_dataset() -> bool:
    """Relance build_dataset.py. Retourne True si succes."""
    print("\n[1/4] Reconstruction du dataset depuis la base...")
    result = subprocess.run(
        [sys.executable, "scripts/build_dataset.py"],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        print("  ECHEC :", result.stderr[-500:])
        return False
    # On garde les dernieres lignes du rapport
    for line in result.stdout.strip().splitlines()[-8:]:
        print("  " + line)
    return True


def evaluate_candidate(horizon: str, n_folds: int = 5) -> dict:
    """Walk-forward sur le dataset courant pour un horizon."""
    full = pd.read_parquet(DATASET)
    label_col = f"label_{horizon}"
    mask = (full[label_col] >= 0) & full[FEATURE_COLUMNS].notna().all(axis=1)
    subset = full[mask]

    X = subset[FEATURE_COLUMNS].astype("float32")
    y = subset[label_col].astype("int8")
    meta = subset[["ticker", "trade_date", f"future_return_{horizon}"]].copy()

    results, importances = evaluate_walk_forward(
        X, y, meta, horizon=horizon, n_folds=n_folds
    )
    accs = [r.accuracy for r in results]
    bases = [r.baseline_accuracy for r in results]
    up_prec = [
        r.per_class_precision.get("UP")
        for r in results
        if r.per_class_precision.get("UP") is not None
    ]
    return {
        "horizon": horizon,
        "rows": len(X),
        "accuracy": float(np.mean(accs)),
        "baseline": float(np.mean(bases)),
        "edge": float(np.mean(accs) - np.mean(bases)),
        "up_precision": float(np.mean(up_prec)) if up_prec else None,
        "top_features": importances.head(5).index.tolist(),
    }


def load_baseline() -> dict:
    if BASELINE_FILE.exists():
        return json.loads(BASELINE_FILE.read_text())
    return {}


def archive_models(stamp: str) -> int:
    """Deplace les modeles actuels dans models/archive/<stamp>/."""
    dest = ARCHIVE / stamp
    dest.mkdir(parents=True, exist_ok=True)
    moved = 0
    for f in MODELS.glob("xgb_*.joblib"):
        shutil.copy2(f, dest / f.name)
        moved += 1
    if BASELINE_FILE.exists():
        shutil.copy2(BASELINE_FILE, dest / BASELINE_FILE.name)
    return moved


def train_and_save(horizon: str) -> Path:
    """Entraine sur TOUT le dataset et ecrit le modele de production."""
    full = pd.read_parquet(DATASET)
    label_col = f"label_{horizon}"
    mask = (full[label_col] >= 0) & full[FEATURE_COLUMNS].notna().all(axis=1)
    X = full.loc[mask, FEATURE_COLUMNS].astype("float32")
    y = full.loc[mask, label_col].astype("int8")

    model = train_xgb(X, y)
    path = MODELS / f"xgb_{horizon}.joblib"
    joblib.dump({"model": model, "features": FEATURE_COLUMNS}, path)
    return path


def main(dry: bool, force: bool) -> None:
    MODELS.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d")

    if not rebuild_dataset():
        return

    print("\n[2/4] Evaluation walk-forward du candidat (~5-10 min)...")
    candidate = {h: evaluate_candidate(h) for h in HORIZONS}

    baseline = load_baseline()
    print(f"\n[3/4] Comparaison au modele en place")
    print(f"  {'HORIZON':<9}{'PRECISION':>11}{'BASELINE':>10}{'EDGE':>8}"
          f"{'UP':>8}   {'REFERENCE':>12}")
    print(f"  {'-'*62}")

    degraded = []
    for h, m in candidate.items():
        ref = baseline.get(h, {})
        ref_edge = ref.get("edge")
        ref_txt = f"{ref_edge*100:+.1f} pts" if ref_edge is not None else "—"
        up = f"{m['up_precision']*100:.0f}%" if m["up_precision"] else "—"
        print(f"  {h:<9}{m['accuracy']*100:>10.1f}%{m['baseline']*100:>9.1f}%"
              f"{m['edge']*100:>+7.1f}{up:>8}   {ref_txt:>12}")
        if ref_edge is not None and m["edge"] < ref_edge - MAX_ACCURACY_DROP:
            degraded.append(h)

    if degraded and not force:
        print(f"\n  DEGRADATION detectee sur : {', '.join(degraded)}")
        print(f"  L'avantage sur la baseline a recule de plus de "
              f"{MAX_ACCURACY_DROP*100:.0f} points.")
        print("  Les modeles en place sont CONSERVES.")
        print("  Causes possibles : regime de marche different, donnees "
              "recentes bruitees, ou surapprentissage precedent.")
        print("  Pour deployer quand meme : --force")
        return

    if dry:
        print("\n[4/4] MODE DRY-RUN : aucun modele deploye.")
        return

    print(f"\n[4/4] Deploiement")
    n = archive_models(stamp)
    if n:
        print(f"  {n} modele(s) archive(s) dans {ARCHIVE / stamp}")

    for h in HORIZONS:
        path = train_and_save(h)
        print(f"  {path} ecrit")

    BASELINE_FILE.write_text(json.dumps(
        {h: {k: v for k, v in m.items() if k != "top_features"}
         for h, m in candidate.items()},
        indent=2,
    ))
    print(f"  Metriques de reference mises a jour : {BASELINE_FILE}")

    print("\n  Les prochains signaux utiliseront ces modeles.")
    print("  ATTENTION : le portefeuille papier melangera desormais des")
    print("  positions issues de deux versions de modele. C'est realiste,")
    print("  mais garde-le en tete au moment d'interpreter la performance.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true",
                        help="Evaluer sans deployer")
    parser.add_argument("--force", action="store_true",
                        help="Deployer meme en cas de degradation")
    args = parser.parse_args()
    main(args.dry_run, args.force)
