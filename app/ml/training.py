"""Entrainement et validation walk-forward des modeles de classification.

WALK-FORWARD PURGE :
- Les splits respectent l'ordre chronologique (train AVANT test)
- Un embargo de `horizon` jours separe train et test pour empecher
  les labels du train de "voir" la periode de test (label leakage)

Baseline de reference : predire toujours la classe majoritaire du train.
Un modele n'a de valeur QUE s'il bat cette baseline.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

import numpy as np
import pandas as pd
from sklearn.metrics import balanced_accuracy_score, confusion_matrix
from sklearn.utils.class_weight import compute_sample_weight

from app.ml.dataset import HORIZONS

LABEL_NAMES = {0: "DOWN", 1: "FLAT", 2: "UP"}


# ----------------------------------------------------------------------------
# Configuration du modele
#
# CONFIGURATION VALIDEE DE BOUT EN BOUT. Ne pas modifier sans repasser le
# backtest complet : la chaine entiere en depend, notamment le seuil de
# conviction de 70 % defini dans app/ml/strategy.py.
#
# Historique des essais (juillet 2026) :
#
# 1. Foret aleatoire 200/4 — ecartee.
#    Legerement plus reguliere (ecart-type 1,6 contre 3,1) mais elle moyenne
#    200 arbres, ce qui lisse les probabilites : maximum ~51 %, donc AUCUN
#    signal au seuil de 70 %.
#
# 2. XGBoost 80 arbres / profondeur 3 / reg_lambda 10 — ecartee.
#    Meilleure precision (37,2 % contre 36,0 %) mais probabilites resserrees
#    (maximum 66 %). Apres recalibration du seuil a 0,473, le backtest donne
#    +5,7 %/an et un alpha de -53 points, contre +12,1 %/an et +40 points
#    pour la configuration ci-dessous. Le trade STBC +803 %, qui portait 40 %
#    du resultat, n'etait plus selectionne.
#
# LECON : la precision de classement ne mesure pas la valeur economique. Un
# modele peut mieux classer en moyenne tout en manquant les rares
# opportunites qui font la performance d'une strategie asymetrique.
#
# Reserve connue : avec ~1 360 observations reellement independantes
# (scripts/analyze_reliability.py), cette configuration est trop complexe au
# regard de la matiere disponible et memorise probablement une part du bruit.
# Une simplification reste souhaitable, mais elle devra etre validee sur le
# BACKTEST, pas sur la precision.
# ----------------------------------------------------------------------------
MODEL_PARAMS = dict(
    n_estimators=300,
    max_depth=5,
    learning_rate=0.05,
    subsample=0.8,
    colsample_bytree=0.8,
)


@dataclass
class FoldResult:
    fold: int
    train_end: str
    test_start: str
    test_end: str
    n_train: int
    n_test: int
    accuracy: float
    balanced_accuracy: float
    baseline_accuracy: float
    confusion: list = field(default_factory=list)
    per_class_precision: dict = field(default_factory=dict)


def walk_forward_splits(
    dates: pd.Series,
    n_folds: int = 5,
    min_train_years: float = 3.0,
    embargo_days: int = 5,
):
    """Genere des splits temporels avec purge.

    Args:
        dates: Serie de dates (une par ligne du dataset, non triee OK)
        n_folds: nombre de periodes de test successives
        min_train_years: taille minimale du premier train
        embargo_days: gap entre fin du train et debut du test

    Yields:
        (fold_idx, train_mask, test_mask, info_dict)
    """
    dates = pd.to_datetime(dates)
    d_min, d_max = dates.min(), dates.max()

    first_test_start = d_min + timedelta(days=int(min_train_years * 365))
    total_test_span = (d_max - first_test_start).days
    fold_span = total_test_span // n_folds

    for k in range(n_folds):
        test_start = first_test_start + timedelta(days=k * fold_span)
        test_end = test_start + timedelta(days=fold_span)
        train_end = test_start - timedelta(days=embargo_days)

        train_mask = dates < train_end
        test_mask = (dates >= test_start) & (dates < test_end)

        if train_mask.sum() == 0 or test_mask.sum() == 0:
            continue

        yield k, train_mask.values, test_mask.values, {
            "train_end": train_end.date().isoformat(),
            "test_start": test_start.date().isoformat(),
            "test_end": test_end.date().isoformat(),
        }


def train_xgb(X_train, y_train, seed: int = 42):
    """Entraine le modele de production (XGBoost multi-classes).

    Les poids d'echantillon equilibrent les trois classes : sans cela le
    modele privilegierait la classe majoritaire.
    """
    from xgboost import XGBClassifier

    weights = compute_sample_weight("balanced", y_train)
    model = XGBClassifier(
        objective="multi:softprob",
        num_class=3,
        eval_metric="mlogloss",
        random_state=seed,
        n_jobs=-1,
        tree_method="hist",
        **MODEL_PARAMS,
    )
    model.fit(X_train, y_train, sample_weight=weights, verbose=False)
    return model


def evaluate_walk_forward(
    X: pd.DataFrame,
    y: pd.Series,
    meta: pd.DataFrame,
    horizon: str = "5d",
    n_folds: int = 5,
) -> tuple[list[FoldResult], pd.DataFrame]:
    """Validation walk-forward complete.

    Returns:
        (resultats par fold, importance moyenne des features)
    """
    embargo = HORIZONS[horizon]["days"]
    results: list[FoldResult] = []
    importances = []

    for k, train_mask, test_mask, info in walk_forward_splits(
        meta["trade_date"], n_folds=n_folds, embargo_days=embargo
    ):
        X_tr, y_tr = X[train_mask], y[train_mask]
        X_te, y_te = X[test_mask], y[test_mask]

        model = train_xgb(X_tr, y_tr)
        y_pred = model.predict(X_te)

        # Baseline : toujours predire la classe majoritaire du train
        majority = int(y_tr.value_counts().idxmax())
        baseline_acc = float((y_te == majority).mean())

        cm = confusion_matrix(y_te, y_pred, labels=[0, 1, 2])
        # Precision par classe : quand le modele dit X, a-t-il raison ?
        with np.errstate(divide="ignore", invalid="ignore"):
            prec = np.diag(cm) / cm.sum(axis=0)
        per_class = {
            LABEL_NAMES[i]: (round(float(p), 3) if not np.isnan(p) else None)
            for i, p in enumerate(prec)
        }

        results.append(
            FoldResult(
                fold=k,
                train_end=info["train_end"],
                test_start=info["test_start"],
                test_end=info["test_end"],
                n_train=len(X_tr),
                n_test=len(X_te),
                accuracy=float((y_pred == y_te).mean()),
                balanced_accuracy=float(balanced_accuracy_score(y_te, y_pred)),
                baseline_accuracy=baseline_acc,
                confusion=cm.tolist(),
                per_class_precision=per_class,
            )
        )
        importances.append(
            pd.Series(model.feature_importances_, index=X.columns)
        )

    imp_df = (
        pd.concat(importances, axis=1).mean(axis=1).sort_values(ascending=False)
        if importances
        else pd.DataFrame()
    )
    return results, imp_df


def print_report(results: list[FoldResult], importances: pd.Series, horizon: str) -> None:
    """Affiche un rapport lisible."""
    print(f"\n{'='*72}")
    print(f"  WALK-FORWARD — horizon {horizon}")
    print(f"{'='*72}")
    print(f"  {'Fold':<5}{'Test period':<26}{'Acc':>7}{'BalAcc':>8}{'Baseline':>10}")
    print(f"  {'-'*68}")
    for r in results:
        beat = "+" if r.accuracy > r.baseline_accuracy else "-"
        print(
            f"  {r.fold:<5}{r.test_start} -> {r.test_end:<12}"
            f"{r.accuracy*100:>6.1f}%{r.balanced_accuracy*100:>7.1f}%"
            f"{r.baseline_accuracy*100:>9.1f}% {beat}"
        )
    accs = [r.accuracy for r in results]
    bals = [r.balanced_accuracy for r in results]
    bases = [r.baseline_accuracy for r in results]
    print(f"  {'-'*68}")
    print(
        f"  {'MOY':<5}{'':<26}{np.mean(accs)*100:>6.1f}%"
        f"{np.mean(bals)*100:>7.1f}%{np.mean(bases)*100:>9.1f}%"
    )

    print(f"\n  Precision par classe (dernier fold) :")
    for cls, p in results[-1].per_class_precision.items():
        val = f"{p*100:.1f}%" if p is not None else "n/a"
        print(f"    {cls:<6}: {val}")

    print(f"\n  TOP 10 features les plus importantes :")
    for name, val in importances.head(10).items():
        bar = "#" * int(val * 200)
        print(f"    {name:<20} {val:.3f} {bar}")