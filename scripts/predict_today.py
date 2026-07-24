"""Entraine les modeles finaux et genere les predictions du jour.

Usage :
    python scripts/predict_today.py

Sortie : tableau des signaux par ticker + modeles sauvegardes dans models/
"""

from pathlib import Path

import joblib
import pandas as pd

from app.ml.dataset import FEATURE_COLUMNS, HORIZONS
from app.ml.training import LABEL_NAMES, train_xgb

DATASET = Path("data/ml_dataset.parquet")
MODELS_DIR = Path("models")


def main() -> None:
    full = pd.read_parquet(DATASET)
    full["trade_date"] = pd.to_datetime(full["trade_date"])
    last_date = full["trade_date"].max()
    print(f"\nDataset : {len(full):,} lignes | Derniere seance : {last_date.date()}")

    MODELS_DIR.mkdir(exist_ok=True)
    predictions = {}

    for horizon in HORIZONS:
        label_col = f"label_{horizon}"

        # Entrainement sur TOUTES les lignes labellisees
        train_mask = (full[label_col] >= 0) & full[FEATURE_COLUMNS].notna().all(axis=1)
        X_train = full.loc[train_mask, FEATURE_COLUMNS].astype("float32")
        y_train = full.loc[train_mask, label_col].astype("int8")

        print(f"\nEntrainement {horizon} sur {len(X_train):,} lignes...")
        model = train_xgb(X_train, y_train)

        model_path = MODELS_DIR / f"xgb_{horizon}.joblib"
        joblib.dump({"model": model, "features": FEATURE_COLUMNS}, model_path)
        print(f"  Modele sauvegarde : {model_path}")

        # Prediction sur la DERNIERE ligne de chaque ticker
        latest = (
            full.sort_values("trade_date")
            .groupby("ticker")
            .tail(1)
            .dropna(subset=FEATURE_COLUMNS)
        )
        X_pred = latest[FEATURE_COLUMNS].astype("float32")
        probas = model.predict_proba(X_pred)

        for i, (_, row) in enumerate(latest.iterrows()):
            t = row["ticker"]
            if t not in predictions:
                predictions[t] = {"close": row["close"], "date": row["trade_date"].date()}
            p_down, p_flat, p_up = probas[i]
            pred_class = LABEL_NAMES[int(probas[i].argmax())]
            predictions[t][horizon] = {
                "signal": pred_class,
                "p_up": round(float(p_up), 3),
                "p_down": round(float(p_down), 3),
            }

    # Tableau final trie par conviction UP a 90j
    print(f"\n{'='*78}")
    print(f"  PREDICTIONS — seance du {last_date.date()}")
    print(f"{'='*78}")
    print(f"  {'TICKER':<8}{'CLOSE':>8} | {'5j':^16} | {'30j':^16} | {'90j':^16}")
    print(f"  {'-'*74}")

    rows = sorted(
        predictions.items(),
        key=lambda kv: kv[1].get("90d", {}).get("p_up", 0),
        reverse=True,
    )
    for ticker, data in rows:
        cells = []
        for h in ("5d", "30d", "90d"):
            if h in data:
                s = data[h]
                cells.append(f"{s['signal']:<5}({s['p_up']*100:>3.0f}% up)")
            else:
                cells.append("n/a")
        print(
            f"  {ticker:<8}{data['close']:>8.0f} | "
            f"{cells[0]:^16} | {cells[1]:^16} | {cells[2]:^16}"
        )

    # Sauvegarde CSV
    out_rows = []
    for ticker, data in rows:
        r = {"ticker": ticker, "close": data["close"], "date": data["date"]}
        for h in ("5d", "30d", "90d"):
            if h in data:
                r[f"signal_{h}"] = data[h]["signal"]
                r[f"p_up_{h}"] = data[h]["p_up"]
        out_rows.append(r)
    out_path = Path("data/predictions_latest.csv")
    pd.DataFrame(out_rows).to_csv(out_path, index=False)
    print(f"\n  Predictions sauvegardees : {out_path}")

    print("\n  RAPPEL PRUDENCE :")
    print("  - Precision UP 90j ~68% en test, mais DOWN peu fiable (19%)")
    print("  - Ces signaux sont un outil d'aide a la decision, pas un oracle")
    print("  - Toujours croiser avec ta connaissance fondamentale du titre")


if __name__ == "__main__":
    main()