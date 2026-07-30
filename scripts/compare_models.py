"""Compare des FAMILLES de modeles, pas des reglages.

Question posee : les arbres de decision sont-ils adaptes a ces donnees ?

Les arbres excellent quand les relations sont non lineaires et les donnees
abondantes. Ici on dispose d'environ 1 360 observations reellement
independantes, de 15 variables, et d'un rapport signal/bruit tres faible.
Dans ces conditions un modele lineaire regularise fait souvent aussi bien,
avec bien moins de latitude pour memoriser.

Familles comparees :
  - regression logistique (L2, plusieurs forces de regularisation)
  - regression logistique elastic-net (selection de variables)
  - foret aleatoire (moyenne d'arbres decorreles, robuste au bruit)
  - gradient boosting (XGBoost, configuration actuelle)
  - analyse discriminante lineaire (tres contraint)

Toutes sont evaluees sur LES MEMES folds, avec les memes variables et le
meme embargo. Seul le modele change.

Usage :
    python scripts/compare_models.py
    python scripts/compare_models.py --horizon 5d --folds 5
"""

import argparse
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

from app.ml.dataset import FEATURE_COLUMNS, HORIZONS
from app.ml.training import walk_forward_splits

warnings.filterwarnings("ignore")
DATASET = Path("data/ml_dataset.parquet")


def build_models() -> dict:
    """Une instance neuve par appel : les modeles gardent leur etat."""
    from sklearn.discriminant_analysis import LinearDiscriminantAnalysis
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import Pipeline
    from sklearn.preprocessing import StandardScaler
    from xgboost import XGBClassifier

    def linear(name_c: float, penalty: str = "l2", l1_ratio: float | None = None):
        # Les modeles lineaires exigent des variables mises a l'echelle :
        # sans cela, atr_14 (en centaines de FCFA) ecraserait rsi_14 (0-100).
        return Pipeline([
            ("scale", StandardScaler()),
            ("clf", LogisticRegression(
                C=name_c, penalty=penalty, l1_ratio=l1_ratio,
                solver="saga" if penalty == "elasticnet" else "lbfgs",
                max_iter=2000, class_weight="balanced", random_state=42,
            )),
        ])

    return {
        "logistique C=0.01 (tres contrainte)": linear(0.01),
        "logistique C=0.1": linear(0.1),
        "logistique C=1.0": linear(1.0),
        "elastic-net C=0.1": linear(0.1, "elasticnet", 0.5),
        "analyse discriminante lineaire": Pipeline([
            ("scale", StandardScaler()),
            ("clf", LinearDiscriminantAnalysis(solver="lsqr", shrinkage="auto")),
        ]),
        "foret aleatoire (200, prof.4)": RandomForestClassifier(
            n_estimators=200, max_depth=4, min_samples_leaf=50,
            class_weight="balanced", random_state=42, n_jobs=-1,
        ),
        "foret aleatoire (300, prof.6)": RandomForestClassifier(
            n_estimators=300, max_depth=6, min_samples_leaf=20,
            class_weight="balanced", random_state=42, n_jobs=-1,
        ),
        "XGBoost (80 arbres, prof.3)": XGBClassifier(
            n_estimators=80, max_depth=3, learning_rate=0.05, reg_lambda=10.0,
            subsample=0.8, colsample_bytree=0.8, objective="multi:softprob",
            num_class=3, eval_metric="mlogloss", random_state=42,
            n_jobs=-1, tree_method="hist",
        ),
    }


def fit_predict(model, X_tr, y_tr, X_te):
    """Entraine et predit, en gerant la ponderation des classes."""
    from sklearn.utils.class_weight import compute_sample_weight
    from xgboost import XGBClassifier

    if isinstance(model, XGBClassifier):
        # XGBoost n'a pas de class_weight : on passe par sample_weight
        w = compute_sample_weight("balanced", y_tr)
        model.fit(X_tr, y_tr, sample_weight=w, verbose=False)
    else:
        model.fit(X_tr, y_tr)
    return model.predict(X_te)


def main(horizon: str, folds: int) -> None:
    full = pd.read_parquet(DATASET)
    full["trade_date"] = pd.to_datetime(full["trade_date"])
    label_col = f"label_{horizon}"

    mask = (full[label_col] >= 0) & full[FEATURE_COLUMNS].notna().all(axis=1)
    subset = full[mask]
    X = subset[FEATURE_COLUMNS].astype("float32")
    y = subset[label_col].astype("int8")
    meta = subset[["ticker", "trade_date"]].copy()

    names = list(build_models())
    print(f"\n  {len(subset):,} lignes, {len(FEATURE_COLUMNS)} variables, "
          f"horizon {horizon}")
    print(f"  {len(names)} familles x {folds} folds = "
          f"{len(names)*folds} entrainements\n")

    embargo = HORIZONS[horizon]["days"]
    scores: dict[str, list[float]] = {n: [] for n in names}
    up_prec: dict[str, list[float]] = {n: [] for n in names}
    baselines: list[float] = []

    for k, train_mask, test_mask, info in walk_forward_splits(
        meta["trade_date"], n_folds=folds, embargo_days=embargo
    ):
        X_tr, y_tr = X[train_mask], y[train_mask]
        X_te, y_te = X[test_mask], y[test_mask]
        majority = int(y_tr.value_counts().idxmax())
        baselines.append(float((y_te == majority).mean()))
        print(f"  fold {k} : test {info['test_start']} -> {info['test_end']}"
              f"  ({len(X_te):,} lignes)")

        models = build_models()
        for name in names:
            pred = fit_predict(models[name], X_tr, y_tr, X_te)
            scores[name].append(float((pred == y_te).mean()))
            # Precision sur la classe UP : quand le modele annonce une
            # hausse, a-t-il raison ? C'est le chiffre qui compte pour
            # un signal d'achat.
            up_pred = pred == 2
            up_prec[name].append(
                float((y_te[up_pred] == 2).mean()) if up_pred.any() else np.nan
            )

    base = float(np.mean(baselines))
    rows = []
    for name in names:
        m = float(np.mean(scores[name]))
        s = float(np.std(scores[name]))
        u = float(np.nanmean(up_prec[name]))
        wins = sum(1 for a, b in zip(scores[name], baselines) if a > b)
        rows.append((name, m, s, m - base, u, wins))
    rows.sort(key=lambda r: r[1], reverse=True)

    print(f"\n{'='*78}")
    print(f"  COMPARAISON DES FAMILLES — horizon {horizon}")
    print(f"{'='*78}")
    print(f"  {'MODELE':<36}{'PRECIS.':>9}{'E-TYPE':>8}{'EDGE':>8}"
          f"{'UP':>8}{'FOLDS+':>8}")
    print(f"  {'-'*74}")
    for name, m, s, edge, u, wins in rows:
        up = f"{u*100:.0f}%" if not np.isnan(u) else "—"
        print(f"  {name:<36}{m*100:>8.1f}%{s*100:>8.1f}{edge*100:>+8.1f}"
              f"{up:>8}{wins}/{folds:>7}")
    print(f"  {'baseline (classe majoritaire)':<36}{base*100:>8.1f}%")

    best = rows[0]
    print(f"\n  LECTURE :")
    print(f"  Meilleure famille : {best[0]} ({best[1]*100:.1f} %)")
    print(f"  'FOLDS+' compte les periodes ou le modele bat la baseline.")
    print(f"  C'est un test apparie, plus fiable que la moyenne seule :")
    print(f"  battre la baseline sur 5 folds sur 5 vaut mieux qu'une bonne")
    print(f"  moyenne portee par une seule periode favorable.")
    print(f"  L'ecart-type mesure la stabilite entre periodes.")

    linear_best = max((r for r in rows if "logistique" in r[0]
                       or "discriminante" in r[0] or "elastic" in r[0]),
                      key=lambda r: r[1], default=None)
    tree_best = max((r for r in rows if "foret" in r[0] or "XGBoost" in r[0]),
                    key=lambda r: r[1], default=None)
    if linear_best and tree_best:
        diff = (linear_best[1] - tree_best[1]) * 100
        print(f"\n  Lineaire ({linear_best[1]*100:.1f} %) contre "
              f"arbres ({tree_best[1]*100:.1f} %) : {diff:+.1f} point(s).")
        if abs(diff) < 1.0:
            print(f"  Ecart negligeable : preferer le lineaire, plus simple,")
            print(f"  plus rapide et dont les coefficients sont interpretables.")
        elif diff > 0:
            print(f"  Le lineaire l'emporte : les relations sont essentiellement")
            print(f"  lineaires et les arbres ajustaient du bruit.")
        else:
            print(f"  Les arbres l'emportent : il existe des effets de seuil ou")
            print(f"  d'interaction qu'un modele lineaire ne capte pas.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--horizon", default="90d", choices=list(HORIZONS.keys()))
    parser.add_argument("--folds", type=int, default=5)
    args = parser.parse_args()
    main(args.horizon, args.folds)
