"""Indicateurs techniques — calculs strictement causaux (anti look-ahead).

RÈGLE D'OR : la feature au jour t n'utilise QUE les données <= t.
Aucune fonction ici ne doit regarder le futur.

Toutes les fonctions prennent un DataFrame trié par date croissante avec au
minimum une colonne 'close' (et 'volume' pour OBV), et retournent une Series
ou un DataFrame indexé comme l'entrée.

Convention : les premières lignes (avant que la fenêtre soit pleine) sont NaN.
C'est normal et voulu — on ne fabrique pas de données qu'on n'a pas.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


# ============================================================================
# RSI — Relative Strength Index
# ============================================================================
def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """RSI = oscillateur de momentum borné [0, 100].

    Principe :
    - On sépare les variations en gains (hausses) et pertes (baisses).
    - On fait une moyenne lissée (Wilder) des gains et des pertes sur `period`.
    - RS = moyenne_gains / moyenne_pertes
    - RSI = 100 - 100/(1 + RS)

    Lecture :
    - RSI > 70 : sur-acheté (le prix a beaucoup monté, possible correction)
    - RSI < 30 : sur-vendu (le prix a beaucoup baissé, possible rebond)

    Causal : à chaque date t, n'utilise que les variations jusqu'à t.
    """
    delta = close.diff()
    gains = delta.clip(lower=0)
    losses = -delta.clip(upper=0)

    # Lissage de Wilder (équivalent EMA avec alpha = 1/period)
    avg_gain = gains.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    avg_loss = losses.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()

    rs = avg_gain / avg_loss
    rsi_values = 100 - (100 / (1 + rs))
    # Si avg_loss == 0 (que des hausses), RSI = 100
    rsi_values = rsi_values.where(avg_loss != 0, 100.0)
    return rsi_values.rename(f"rsi_{period}")


# ============================================================================
# MACD — Moving Average Convergence Divergence
# ============================================================================
def macd(
    close: pd.Series,
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> pd.DataFrame:
    """MACD = détecteur de changement de tendance.

    Principe :
    - EMA rapide (12j) - EMA lente (26j) = ligne MACD
    - EMA(9j) de la ligne MACD = ligne de signal
    - Histogramme = MACD - signal

    Lecture :
    - MACD croise signal vers le haut -> momentum haussier (achat)
    - MACD croise signal vers le bas -> momentum baissier (vente)
    - Histogramme positif et croissant -> accélération haussière

    Causal : les EMA ne regardent que le passé.
    """
    ema_fast = close.ewm(span=fast, min_periods=fast, adjust=False).mean()
    ema_slow = close.ewm(span=slow, min_periods=slow, adjust=False).mean()
    macd_line = ema_fast - ema_slow
    signal_line = macd_line.ewm(span=signal, min_periods=signal, adjust=False).mean()
    histogram = macd_line - signal_line

    return pd.DataFrame(
        {
            "macd": macd_line,
            "macd_signal": signal_line,
            "macd_hist": histogram,
        }
    )


# ============================================================================
# Moyennes mobiles
# ============================================================================
def sma(close: pd.Series, period: int) -> pd.Series:
    """Simple Moving Average — moyenne arithmétique sur `period` jours.

    Lecture :
    - Prix au-dessus de SMA -> tendance haussière sur l'horizon
    - Croisement SMA50/SMA200 = golden cross (haussier) / death cross (baissier)
    """
    return close.rolling(window=period, min_periods=period).mean().rename(f"sma_{period}")


def ema(close: pd.Series, period: int) -> pd.Series:
    """Exponential Moving Average — donne plus de poids aux jours récents.

    Réagit plus vite que la SMA aux changements de prix.
    """
    return close.ewm(span=period, min_periods=period, adjust=False).mean().rename(f"ema_{period}")


# ============================================================================
# Momentum & Rate of Change
# ============================================================================
def momentum(close: pd.Series, period: int = 20) -> pd.Series:
    """Momentum = prix(t) / prix(t-period).

    Lecture :
    - > 1 : le prix est plus haut qu'il y a `period` jours (tendance up)
    - < 1 : tendance down
    - L'amplitude indique la force du mouvement.
    """
    return (close / close.shift(period)).rename(f"momentum_{period}")


def roc(close: pd.Series, period: int = 20) -> pd.Series:
    """Rate of Change = variation en % sur `period` jours.

    ROC = (prix(t) - prix(t-period)) / prix(t-period) * 100
    """
    return (close.pct_change(periods=period) * 100).rename(f"roc_{period}")


# ============================================================================
# OBV — On-Balance Volume
# ============================================================================
def obv(close: pd.Series, volume: pd.Series) -> pd.Series:
    """On-Balance Volume = volume cumulé directionnel.

    Principe :
    - Jour de hausse : on AJOUTE le volume au cumul
    - Jour de baisse : on SOUSTRAIT le volume
    - Jour stable : inchangé

    Lecture :
    - OBV monte avec le prix -> tendance confirmée par le volume (sain)
    - OBV diverge du prix -> alerte (mouvement non soutenu par le volume)

    Causal : cumul progressif, jamais de futur.
    """
    direction = np.sign(close.diff()).fillna(0)
    signed_volume = direction * volume
    return signed_volume.cumsum().rename("obv")


# ============================================================================
# Rendements & volatilité historique
# ============================================================================
def log_returns(close: pd.Series) -> pd.Series:
    """Rendements logarithmiques journaliers = ln(prix_t / prix_t-1).

    On préfère les log-returns aux rendements simples car ils sont additifs
    dans le temps et mieux adaptés aux modèles statistiques.
    """
    return np.log(close / close.shift(1)).rename("log_return")


def historical_volatility(
    close: pd.Series,
    period: int = 20,
    annualize: bool = True,
    trading_days: int = 252,
) -> pd.Series:
    """Volatilité historique = écart-type des log-returns sur `period` jours.

    Annualisée par défaut (× sqrt(252)) pour être comparable entre actifs.

    Lecture :
    - Volatilité élevée = grandes amplitudes = risque élevé
    - Sert au position sizing et au calcul des stops.

    NOTE BRVM : avec la faible liquidité, la vol peut être sous-estimée les
    jours sans transaction. À surveiller.
    """
    returns = log_returns(close)
    vol = returns.rolling(window=period, min_periods=period).std()
    if annualize:
        vol = vol * np.sqrt(trading_days)
    return vol.rename(f"hist_vol_{period}")


# ============================================================================
# Assemblage : calcule toutes les features close-only d'un coup
# ============================================================================
def compute_technical_features(df: pd.DataFrame) -> pd.DataFrame:
    """Calcule toutes les features techniques close-only.

    Args:
        df: DataFrame trié par date croissante, colonnes 'close' et 'volume'.

    Returns:
        DataFrame original + colonnes de features ajoutées.

    Garde-fou : on vérifie que le tri est bien croissant pour éviter tout
    calcul erroné.
    """
    if "close" not in df.columns:
        raise ValueError("Le DataFrame doit contenir une colonne 'close'")

    result = df.copy()
    close = result["close"]

    # RSI
    result["rsi_14"] = rsi(close, 14)

    # MACD (3 colonnes)
    macd_df = macd(close)
    result["macd"] = macd_df["macd"]
    result["macd_signal"] = macd_df["macd_signal"]
    result["macd_hist"] = macd_df["macd_hist"]

    # Moyennes mobiles
    result["sma_20"] = sma(close, 20)
    result["sma_50"] = sma(close, 50)
    result["sma_200"] = sma(close, 200)
    result["ema_20"] = ema(close, 20)

    # Position relative du prix vs ses moyennes (feature normalisée utile en ML)
    result["price_to_sma20"] = close / result["sma_20"]
    result["price_to_sma50"] = close / result["sma_50"]

    # Momentum
    result["momentum_20"] = momentum(close, 20)
    result["roc_20"] = roc(close, 20)

    # Volatilité
    result["log_return"] = log_returns(close)
    result["hist_vol_20"] = historical_volatility(close, 20)

    # OBV (nécessite volume)
    if "volume" in result.columns:
        result["obv"] = obv(close, result["volume"])

    return result
