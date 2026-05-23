"""Assemblage de la matrice de features complete + hash de reproductibilite.

build_feature_matrix() combine :
- features techniques (technical.py)
- features volatilite ATR/Bollinger (volatility.py) si high/low dispo
- regimes + GARCH (regime.py)

Et calcule un feature_hash deterministe pour la tracabilite (un meme jeu
d'inputs produit toujours le meme hash).
"""

from __future__ import annotations

import hashlib
import json

import pandas as pd

from app.ml.features.regime import compute_regime_features
from app.ml.features.technical import compute_technical_features
from app.ml.features.volatility import compute_volatility_features

FEATURE_VERSION = "v1.0.0"


def build_feature_matrix(df: pd.DataFrame, with_garch: bool = True) -> pd.DataFrame:
    """Construit la matrice de features complete pour un ticker.

    Args:
        df: DataFrame trie par date croissante. Colonnes requises : 'close'.
            Optionnelles : 'volume' (pour OBV), 'high'/'low' (pour ATR/Bollinger).
        with_garch: calcule GARCH si True.

    Returns:
        DataFrame enrichi de toutes les features disponibles.

    La fonction est tolerante : si high/low manquent, elle saute ATR/Bollinger
    mais calcule tout le reste.
    """
    if "close" not in df.columns:
        raise ValueError("Le DataFrame doit contenir une colonne 'close'")

    # 1. Features techniques (close + volume)
    result = compute_technical_features(df)

    # 2. Features volatilite (si high/low disponibles)
    if {"high", "low"}.issubset(result.columns):
        # On ne garde que les nouvelles colonnes pour ne pas dupliquer
        vol_df = compute_volatility_features(result[["high", "low", "close"]])
        new_cols = [c for c in vol_df.columns if c not in ("high", "low", "close")]
        for col in new_cols:
            result[col] = vol_df[col]

    # 3. Regimes + GARCH
    regime_df = compute_regime_features(result[["close"]], with_garch=with_garch)
    for col in ("regime_trend", "regime_vol", "garch_vol"):
        if col in regime_df.columns:
            result[col] = regime_df[col]

    return result


def compute_feature_hash(row: pd.Series, feature_cols: list[str]) -> str:
    """Calcule un hash SHA-256 deterministe d'une ligne de features.

    Sert a la reproductibilite : on peut prouver qu'une prediction a ete faite
    a partir d'un jeu de features precis.

    Les NaN sont normalises en 'null', les floats arrondis a 6 decimales pour
    eviter les divergences de precision flottante entre machines.
    """
    payload = {}
    for col in sorted(feature_cols):
        if col not in row.index:
            continue
        val = row[col]
        if pd.isna(val):
            payload[col] = None
        elif isinstance(val, (int, float)):
            payload[col] = round(float(val), 6)
        else:
            payload[col] = str(val)

    serialized = json.dumps(payload, sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()
