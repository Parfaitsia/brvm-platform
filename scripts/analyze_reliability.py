"""Mesure la fiabilite statistique des resultats de validation.

Trois questions, dans l'ordre :

1. Combien d'observations REELLEMENT independantes contient le dataset ?
   Deux labels a 90 jours separes d'un jour partagent 89 jours de futur :
   ils ne constituent pas deux informations distinctes.

2. Quelle est la marge d'incertitude sur la precision annoncee ?
   Un avantage de +3,3 points ne vaut rien si l'intervalle de confiance
   fait +/- 5 points.

3. Le modele est-il trop complexe pour la matiere disponible ?
   On compare la configuration actuelle a des versions simplifiees, sur
   les memes folds. Un modele simple qui fait aussi bien est preferable :
   il a moins de latitude pour memoriser.

Usage :
    python scripts/analyze_reliability.py
    python scripts/analyze_reliability.py --horizon 5d
"""

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from app.ml.dataset import FEATURE_COLUMNS, HORIZONS
from app.ml.training import walk_forward_splits

DATASET = Path("data/ml_dataset.parquet")


# ============================================================================
# 1. Taille effective de l'echantillon
# ============================================================================
def uniqueness_by_ticker(dates: pd.Series, horizon_days: int) -> np.ndarray:
    """Unicite moyenne de chaque observation d'une serie.

    Pour l'observation i, la fenetre de label couvre [t_i, t_i + horizon].
    La concurrence a une date donnee est le nombre de fenetres qui la
    couvrent. L'unicite est la moyenne de 1/concurrence sur la fenetre.
    """
    n = len(dates)
    if n == 0:
        return np.array([])

    d = pd.to_datetime(dates).sort_values().to_numpy()
    # Indice de fin de fenetre pour chaque observation
    ends = np.searchsorted(d, d + np.timedelta64(horizon_days, "D"), side="right") - 1
    ends = np.minimum(ends, n - 1)

    # Concurrence par difference finie : +1 au debut, -1 apres la fin
    delta = np.zeros(n + 1)
    np.add.at(delta, np.arange(n), 1)
    np.add.at(delta, ends + 1, -1)
    concurrency = np.cumsum(delta)[:n]
    concurrency = np.maximum(concurrency, 1)

    inv = 1.0 / concurrency
    cum = np.concatenate([[0.0], np.cumsum(inv)])
    span = ends - np.arange(n) + 1
    return (cum[ends + 1] - cum[np.arange(n)]) / span


def effective_sample_size(df: pd.DataFrame, horizon_days: int) -> dict:
    """Taille effective, par ticker puis pour l'ensemble."""
    per_ticker = {}
    total_rows = 0
    total_effective = 0.0
    all_uniq = []

    for ticker, grp in df.groupby("ticker"):
        u = uniqueness_by_ticker(grp["trade_date"], horizon_days)
        if len(u) == 0:
            continue
        per_ticker[ticker] = {"rows": len(u), "effective": float(u.sum())}
        total_rows += len(u)
        total_effective += float(u.sum())
        all_uniq.append(u)

    uniq = np.concatenate(all_uniq) if all_uniq else np.array([])
    return {
        "rows": total_rows,
        "effective": total_effective,
        "ratio": total_effective / total_rows if total_rows else 0.0,
        "uniqueness_mean": float(uniq.mean()) if len(uniq) else 0.0,
        "uniqueness_std": float(uniq.std()) if len(uniq) else 0.0,
        "uniqueness_min": float(uniq.min()) if len(uniq) else 0.0,
        "uniqueness_max": float(uniq.max()) if len(uniq) else 0.0,
        "per_ticker": per_ticker,
    }


# ============================================================================
# 2. Incertitude sur la precision
# ============================================================================
def accuracy_interval(accuracy: float, effective_n: float) -> tuple[float, float]:
    """Intervalle de confiance a 95 % pour une proportion.

    Calcule sur la taille EFFECTIVE, pas sur le nombre de lignes : c'est
    ce qui distingue une marge honnete d'une marge illusoire.
    """
    if effective_n <= 1:
        return (0.0, 1.0)
    se = np.sqrt(accuracy * (1 - accuracy) / effective_n)
    return (max(0.0, accuracy - 1.96 * se), min(1.0, accuracy + 1.96 * se))


# ============================================================================
# 3. Complexite du modele
# ============================================================================
CONFIGS = {
    "actuel (300 arbres, prof. 5)": dict(n_estimators=300, max_depth=5,
                                         learning_rate=0.05, reg_lambda=1.0),
    "moyen  (150 arbres, prof. 4)": dict(n_estimators=150, max_depth=4,
                                         learning_rate=0.05, reg_lambda=5.0),
    "simple ( 80 arbres, prof. 3)": dict(n_estimators=80, max_depth=3,
                                         learning_rate=0.05, reg_lambda=10.0),
    "minimal( 50 arbres, prof. 2)": dict(n_estimators=50, max_depth=2,
                                         learning_rate=0.08, reg_lambda=20.0),
}


def train_config(X_train, y_train, params: dict, seed: int = 42):
    from sklearn.utils.class_weight import compute_sample_weight
    from xgboost import XGBClassifier

    weights = compute_sample_weight("balanced", y_train)
    model = XGBClassifier(
        objective="multi:softprob", num_class=3, eval_metric="mlogloss",
        subsample=0.8, colsample_bytree=0.8, random_state=seed,
        n_jobs=-1, tree_method="hist", **params,
    )
    model.fit(X_train, y_train, sample_weight=weights, verbose=False)
    return model


def compare_complexity(X, y, meta, horizon: str, n_folds: int) -> dict:
    embargo = HORIZONS[horizon]["days"]
    results: dict[str, list[float]] = {name: [] for name in CONFIGS}
    baselines: list[float] = []

    for _, train_mask, test_mask, _ in walk_forward_splits(
        meta["trade_date"], n_folds=n_folds, embargo_days=embargo
    ):
        X_tr, y_tr = X[train_mask], y[train_mask]
        X_te, y_te = X[test_mask], y[test_mask]
        majority = int(y_tr.value_counts().idxmax())
        baselines.append(float((y_te == majority).mean()))

        for name, params in CONFIGS.items():
            model = train_config(X_tr, y_tr, params)
            pred = model.predict(X_te)
            results[name].append(float((pred == y_te).mean()))

    return {"configs": results, "baseline": baselines}


# ============================================================================
def main(horizon: str, folds: int) -> None:
    full = pd.read_parquet(DATASET)
    full["trade_date"] = pd.to_datetime(full["trade_date"])
    label_col = f"label_{horizon}"
    h_days = HORIZONS[horizon]["days"]

    mask = (full[label_col] >= 0) & full[FEATURE_COLUMNS].notna().all(axis=1)
    subset = full[mask]

    print(f"\n{'='*72}")
    print(f"  FIABILITE STATISTIQUE — horizon {horizon}")
    print(f"{'='*72}")

    # --- 1. Taille effective ---
    ess = effective_sample_size(subset, h_days)
    print(f"\n[1/3] TAILLE EFFECTIVE DE L'ECHANTILLON")
    print(f"  {'-'*66}")
    print(f"  Lignes du dataset              : {ess['rows']:>10,}")
    print(f"  Observations independantes     : {ess['effective']:>10,.0f}")
    print(f"  Ratio                          : {ess['ratio']*100:>9.2f} %")
    print(f"  Unicite moyenne par observation: {ess['uniqueness_mean']:>10.4f} "
          f"(ecart-type {ess['uniqueness_std']:.4f})")
    print(f"  Etendue                        : {ess['uniqueness_min']:.4f} "
          f"a {ess['uniqueness_max']:.4f}")

    if ess["uniqueness_std"] < ess["uniqueness_mean"] * 0.2:
        print(f"\n  L'unicite est quasi CONSTANTE : ponderer les observations")
        print(f"  par cette valeur reviendrait a multiplier tous les poids par")
        print(f"  la meme constante, sans effet sur l'entrainement. C'est la")
        print(f"  consequence d'un horizon fixe. La ponderation par unicite")
        print(f"  n'a d'interet qu'avec des horizons variables (triple-barrier).")

    top = sorted(ess["per_ticker"].items(),
                 key=lambda kv: kv[1]["effective"], reverse=True)[:5]
    print(f"\n  Observations effectives par ticker (5 premiers) :")
    for t, v in top:
        print(f"    {t:<7}{v['rows']:>7,} lignes  ->  {v['effective']:>6.1f} effectives")

    # --- 2 & 3. Complexite et incertitude ---
    X = subset[FEATURE_COLUMNS].astype("float32")
    y = subset[label_col].astype("int8")
    meta = subset[["ticker", "trade_date"]].copy()

    print(f"\n[2/3] COMPLEXITE DU MODELE ({folds} folds, ~{folds*4} entrainements)")
    print(f"  {'-'*66}")
    comp = compare_complexity(X, y, meta, horizon, folds)
    base_mean = float(np.mean(comp["baseline"]))

    print(f"  {'CONFIGURATION':<30}{'PRECISION':>11}{'ECART-TYPE':>12}{'EDGE':>9}")
    print(f"  {'-'*66}")
    for name, accs in comp["configs"].items():
        m, s = float(np.mean(accs)), float(np.std(accs))
        print(f"  {name:<30}{m*100:>10.1f}%{s*100:>11.1f}"
              f"{(m-base_mean)*100:>+8.1f}")
    print(f"  {'baseline (classe majoritaire)':<30}{base_mean*100:>10.1f}%")

    # --- 3. Incertitude ---
    print(f"\n[3/3] MARGE D'INCERTITUDE")
    print(f"  {'-'*66}")
    # Taille effective moyenne d'un fold de test
    eff_per_fold = ess["effective"] / folds
    print(f"  Observations effectives par fold de test : ~{eff_per_fold:.0f}")
    print()
    print(f"  {'CONFIGURATION':<30}{'PRECISION':>11}{'IC 95 %':>22}")
    print(f"  {'-'*66}")
    for name, accs in comp["configs"].items():
        m = float(np.mean(accs))
        lo, hi = accuracy_interval(m, ess["effective"])
        print(f"  {name:<30}{m*100:>10.1f}%   "
              f"[{lo*100:>5.1f} % ; {hi*100:>5.1f} %]")
    lo, hi = accuracy_interval(base_mean, ess["effective"])
    print(f"  {'baseline':<30}{base_mean*100:>10.1f}%   "
          f"[{lo*100:>5.1f} % ; {hi*100:>5.1f} %]")

    best = max(comp["configs"].items(), key=lambda kv: np.mean(kv[1]))
    best_m = float(np.mean(best[1]))
    lo_b, _ = accuracy_interval(best_m, ess["effective"])
    _, hi_base = accuracy_interval(base_mean, ess["effective"])

    print(f"\n  LECTURE :")
    if lo_b > hi_base:
        print(f"  Les intervalles ne se recouvrent pas : l'avantage sur la")
        print(f"  baseline est statistiquement etabli.")
    else:
        print(f"  Les intervalles se RECOUVRENT ({lo_b*100:.1f} % contre "
              f"{hi_base*100:.1f} %) :")
        print(f"  l'avantage mesure n'est pas distinguable du hasard avec")
        print(f"  certitude. Il peut etre reel, mais l'echantillon effectif")
        print(f"  est trop petit pour l'affirmer.")
    print(f"\n  L'ecart-type entre folds mesure la stabilite : un modele qui")
    print(f"  varie beaucoup d'une periode a l'autre est peu fiable, meme si")
    print(f"  sa moyenne est bonne.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--horizon", default="90d", choices=list(HORIZONS.keys()))
    parser.add_argument("--folds", type=int, default=5)
    args = parser.parse_args()
    main(args.horizon, args.folds)
