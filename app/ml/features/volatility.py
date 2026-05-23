"""Indicateurs de volatilite necessitant high/low : ATR et Bollinger Bands.

Calculs strictement causaux (anti look-ahead), comme technical.py.

Ces indicateurs ont besoin des colonnes 'high' et 'low' en plus de 'close'.
Si elles manquent, les fonctions levent une erreur explicite.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


# ============================================================================
# ATR — Average True Range
# ============================================================================
def true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    """True Range = la plus grande de ces 3 valeurs :
    - high - low (amplitude du jour)
    - |high - close_precedent| (gap haussier)
    - |low - close_precedent| (gap baissier)

    Capture la VRAIE amplitude en tenant compte des gaps d'ouverture.
    """
    prev_close = close.shift(1)
    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()
    return pd.concat([tr1, tr2, tr3], axis=1).max(axis=1).rename("true_range")


def atr(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int = 14,
) -> pd.Series:
    """Average True Range = moyenne lissee (Wilder) du True Range sur `period`.

    Usage : placer des stops adaptatifs.
    Exemple : stop_loss = prix_entree - 2 * ATR
    -> stop serre sur titre calme, large sur titre nerveux.

    Causal : utilise uniquement le passe.
    """
    tr = true_range(high, low, close)
    atr_values = tr.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    return atr_values.rename(f"atr_{period}")


# ============================================================================
# Bollinger Bands
# ============================================================================
def bollinger_bands(
    close: pd.Series,
    period: int = 20,
    num_std: float = 2.0,
) -> pd.DataFrame:
    """Bandes de Bollinger = SMA encadree par +/- num_std ecarts-types.

    - Bande haute = SMA + num_std * ecart-type
    - Bande basse = SMA - num_std * ecart-type
    - %B = position du prix dans les bandes [0 = bande basse, 1 = bande haute]
    - largeur = (haute - basse) / SMA -> mesure la volatilite

    Lecture :
    - Prix proche bande haute (%B > 0.8) -> possible sur-achat
    - Prix proche bande basse (%B < 0.2) -> possible sur-vente
    - Bandes resserrees (largeur faible) -> calme, souvent avant cassure

    Causal : rolling n'utilise que le passe.
    """
    middle = close.rolling(window=period, min_periods=period).mean()
    std = close.rolling(window=period, min_periods=period).std()

    upper = middle + num_std * std
    lower = middle - num_std * std
    width = (upper - lower) / middle
    # %B : ou se situe le prix dans les bandes
    percent_b = (close - lower) / (upper - lower)

    return pd.DataFrame(
        {
            "bb_middle": middle,
            "bb_upper": upper,
            "bb_lower": lower,
            "bb_width": width,
            "bb_percent_b": percent_b,
        }
    )


# ============================================================================
# Assemblage des features volatilite (necessitent high/low)
# ============================================================================
def compute_volatility_features(df: pd.DataFrame) -> pd.DataFrame:
    """Calcule ATR + Bollinger. Necessite high, low, close.

    Args:
        df: DataFrame trie par date croissante, colonnes 'high', 'low', 'close'.

    Returns:
        DataFrame original + colonnes ATR et Bollinger.

    Raise:
        ValueError si high/low manquants.
    """
    required = {"high", "low", "close"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"Colonnes manquantes pour volatilite : {missing}")

    result = df.copy()

    # ATR
    result["atr_14"] = atr(result["high"], result["low"], result["close"], 14)

    # Bollinger (5 colonnes)
    bb = bollinger_bands(result["close"], 20, 2.0)
    for col in bb.columns:
        result[col] = bb[col]

    return result
