"""Construction du dataset ML : features + labels + nettoyage.

PRINCIPES CLES :
1. Les FEATURES au jour t n'utilisent que le passe (<= t).
2. Les LABELS au jour t utilisent le futur (t+horizon) — c'est la cible.
3. NETTOYAGE : journees aberrantes ecartees, tickers illiquides exclus.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from app.ml.features.matrix import build_feature_matrix

# Horizons de prediction et seuils de classification
HORIZONS: dict[str, dict] = {
    "5d": {"days": 5, "threshold": 0.01},    # ±1%
    "30d": {"days": 30, "threshold": 0.02},  # ±2%
    "90d": {"days": 90, "threshold": 0.05},  # ±5%
}

# Nettoyage
MAX_ABS_DAILY_RETURN = 0.40   # au-dela = erreur de donnees probable
MIN_ROWS_PER_TICKER = 500     # historique minimal pour entrainer
MIN_MEDIAN_VALUE_XOF = 500_000  # liquidite mediane minimale
MAX_ZERO_VOLUME_RATIO = 0.40  # % max de jours a volume nul


def add_labels(df: pd.DataFrame) -> pd.DataFrame:
    """Ajoute rendements futurs et labels pour chaque horizon.

    label : 2 = UP (> +seuil), 1 = FLAT, 0 = DOWN (< -seuil), -1 = inconnu
    """
    result = df.copy()
    close = result["close"]

    for name, cfg in HORIZONS.items():
        h, thr = cfg["days"], cfg["threshold"]
        future_return = close.shift(-h) / close - 1
        result[f"future_return_{name}"] = future_return

        label = pd.Series(1, index=result.index, dtype="int8")
        label[future_return > thr] = 2
        label[future_return < -thr] = 0
        label[future_return.isna()] = -1
        result[f"label_{name}"] = label

    return result


def clean_ticker_data(df: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """Ecarte les journees aberrantes (erreurs de donnees type SAFC x10)."""
    result = df.copy()
    ret = result["close"].pct_change()
    bad = ret.abs() > MAX_ABS_DAILY_RETURN
    bad_next = bad.shift(1, fill_value=False)
    to_drop = bad | bad_next

    report = {"rows_before": len(result), "outliers_dropped": int(to_drop.sum())}
    result = result[~to_drop].reset_index(drop=True)
    report["rows_after"] = len(result)
    return result, report


def is_liquid_enough(df: pd.DataFrame) -> tuple[bool, dict]:
    """Verifie qu'un ticker est assez liquide pour etre modelise."""
    value = df["close"] * df["volume"]
    median_value = float(value.median())
    zero_ratio = float((df["volume"] == 0).mean())

    checks = {
        "median_value_xof": median_value,
        "zero_volume_ratio": round(zero_ratio, 3),
        "rows": len(df),
    }
    ok = (
        len(df) >= MIN_ROWS_PER_TICKER
        and median_value >= MIN_MEDIAN_VALUE_XOF
        and zero_ratio <= MAX_ZERO_VOLUME_RATIO
    )
    return ok, checks


def build_ticker_dataset(
    df: pd.DataFrame,
    ticker: str,
    with_garch: bool = False,
) -> tuple[pd.DataFrame | None, dict]:
    """Pipeline complet pour UN ticker : nettoyage -> features -> labels."""
    report: dict = {"ticker": ticker}

    # 1. Liquidite
    liquid, liq_checks = is_liquid_enough(df)
    report["liquidity"] = liq_checks
    if not liquid:
        report["excluded"] = "illiquide ou historique insuffisant"
        return None, report

    # 2. Nettoyage outliers
    df_clean, clean_report = clean_ticker_data(df)
    report["cleaning"] = clean_report

    if len(df_clean) < MIN_ROWS_PER_TICKER:
        report["excluded"] = "trop court apres nettoyage"
        return None, report

    # 3. Features (causales)
    features = build_feature_matrix(df_clean, with_garch=with_garch)

    # 4. Labels (futur)
    dataset = add_labels(features)

    # 5. Encodage des regimes (str -> int pour XGBoost)
    trend_map = {"BEAR": 0, "SIDEWAYS": 1, "BULL": 2}
    vol_map = {"LOW_VOL": 0, "HIGH_VOL": 1}
    dataset["regime_trend_enc"] = dataset["regime_trend"].map(trend_map)
    dataset["regime_vol_enc"] = dataset["regime_vol"].map(vol_map)

    dataset["ticker"] = ticker
    report["final_rows"] = len(dataset)
    return dataset, report


# Colonnes features pour l'entrainement (v1)
# On N'utilise PAS les valeurs brutes en FCFA (sma_20, obv...) car elles
# dependent du niveau de prix de chaque ticker. Les ratios normalises
# sont comparables entre tickers.
FEATURE_COLUMNS: list[str] = [
    "rsi_14", "macd", "macd_signal", "macd_hist",
    "price_to_sma20", "price_to_sma50",
    "momentum_20", "roc_20", "log_return", "hist_vol_20",
    "atr_14", "bb_width", "bb_percent_b",
    "regime_trend_enc", "regime_vol_enc",
]


def make_training_frame(
    datasets: list[pd.DataFrame],
    horizon: str = "5d",
    with_garch_col: bool = False,
) -> tuple[pd.DataFrame, pd.Series, pd.DataFrame]:
    """Assemble le dataset final multi-tickers pour UN horizon.

    Returns:
        X (features), y (labels 0/1/2), meta (ticker + date + future_return)
    """
    if horizon not in HORIZONS:
        raise ValueError(f"Horizon inconnu : {horizon}")

    full = pd.concat(datasets, ignore_index=True)

    feat_cols = list(FEATURE_COLUMNS)
    if with_garch_col and "garch_vol" in full.columns:
        feat_cols.append("garch_vol")

    label_col = f"label_{horizon}"

    mask = (full[label_col] >= 0) & full[feat_cols].notna().all(axis=1)
    subset = full[mask]

    X = subset[feat_cols].astype("float32")
    y = subset[label_col].astype("int8")
    meta = subset[["ticker", "trade_date", f"future_return_{horizon}"]].copy()

    return X, y, meta