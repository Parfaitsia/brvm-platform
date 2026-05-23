"""Detection de regimes de marche et volatilite GARCH.

Regimes : classe chaque jour en BULL/BEAR/SIDEWAYS + HIGH_VOL/LOW_VOL
selon la tendance (SMA) et la volatilite relative.

GARCH(1,1) : modele la volatilite conditionnelle (volatilite "collante").

Calculs causaux : chaque valeur a t n'utilise que les donnees <= t.
"""

from __future__ import annotations

import warnings

import numpy as np
import pandas as pd


# ============================================================================
# Regimes de marche (regles simples, robustes, explicables)
# ============================================================================
def detect_market_regime(
    close: pd.Series,
    trend_period: int = 50,
    vol_period: int = 20,
    vol_lookback: int = 100,
) -> pd.DataFrame:
    """Classe chaque jour en regime de marche.

    Tendance (via SMA `trend_period`) :
    - prix > SMA et SMA en hausse -> BULL
    - prix < SMA et SMA en baisse -> BEAR
    - sinon -> SIDEWAYS

    Volatilite (vol courante vs sa mediane sur `vol_lookback`) :
    - vol > mediane -> HIGH_VOL, sinon LOW_VOL

    Returns:
        DataFrame avec colonnes 'regime_trend' et 'regime_vol'.

    Causal : SMA, diff et rolling median ne regardent que le passe.
    """
    sma_trend = close.rolling(window=trend_period, min_periods=trend_period).mean()
    sma_slope = sma_trend.diff()

    # Tendance
    trend = pd.Series("SIDEWAYS", index=close.index, dtype="object")
    trend[(close > sma_trend) & (sma_slope > 0)] = "BULL"
    trend[(close < sma_trend) & (sma_slope < 0)] = "BEAR"
    # Avant que la SMA soit calculable -> NaN
    trend[sma_trend.isna()] = None

    # Volatilite relative
    returns = np.log(close / close.shift(1))
    vol = returns.rolling(window=vol_period, min_periods=vol_period).std()
    vol_median = vol.rolling(window=vol_lookback, min_periods=vol_period).median()

    regime_vol = pd.Series(None, index=close.index, dtype="object")
    regime_vol[vol > vol_median] = "HIGH_VOL"
    regime_vol[vol <= vol_median] = "LOW_VOL"

    return pd.DataFrame(
        {
            "regime_trend": trend,
            "regime_vol": regime_vol,
        }
    )


# ============================================================================
# GARCH(1,1) — volatilite conditionnelle
# ============================================================================
def garch_volatility(
    close: pd.Series,
    min_observations: int = 100,
) -> pd.Series:
    """Estime la volatilite conditionnelle via GARCH(1,1).

    Utilise la librairie `arch`. Retourne la volatilite conditionnelle
    estimee pour chaque jour (annualisee).

    IMPORTANT :
    - Necessite au moins `min_observations` points pour converger.
    - Si pas assez de data, retourne une Serie de NaN (honnete).
    - Le modele est estime sur TOUTE la serie fournie ; pour un usage
      strictement causal en production, on le re-estime sur fenetre glissante
      (a faire en Phase 3 si besoin). Ici on fournit l'estimation in-sample
      pour le feature engineering.

    Returns:
        Serie de volatilite conditionnelle annualisee (NaN si echec).
    """
    returns = np.log(close / close.shift(1)).dropna()

    if len(returns) < min_observations:
        # Pas assez de data -> on ne fabrique rien
        return pd.Series(np.nan, index=close.index, name="garch_vol")

    try:
        from arch import arch_model  # import a la volee
    except ImportError:
        warnings.warn(
            "Librairie 'arch' non installee. GARCH ignore. "
            "Installer avec : pip install arch",
            stacklevel=2,
        )
        return pd.Series(np.nan, index=close.index, name="garch_vol")

    try:
        # arch travaille mieux sur des rendements en pourcentage (x100)
        scaled = returns * 100
        model = arch_model(scaled, vol="Garch", p=1, q=1, mean="Constant", dist="normal")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            res = model.fit(disp="off")

        # Volatilite conditionnelle journaliere (en %), reconvertie + annualisee
        cond_vol_daily = res.conditional_volatility / 100
        annualized = cond_vol_daily * np.sqrt(252)

        # Reindexer sur l'index complet (les NaN du debut restent NaN)
        result = pd.Series(np.nan, index=close.index, name="garch_vol")
        result.loc[returns.index] = annualized.values
        return result

    except Exception:  # noqa: BLE001
        # Si le modele ne converge pas, on retourne NaN plutot que de planter
        return pd.Series(np.nan, index=close.index, name="garch_vol")


def compute_regime_features(df: pd.DataFrame, with_garch: bool = True) -> pd.DataFrame:
    """Ajoute les features de regime + GARCH au DataFrame.

    Args:
        df: DataFrame trie par date croissante, colonne 'close'.
        with_garch: si False, saute GARCH (utile pour tests rapides).

    Returns:
        DataFrame enrichi.
    """
    if "close" not in df.columns:
        raise ValueError("Le DataFrame doit contenir une colonne 'close'")

    result = df.copy()
    close = result["close"]

    regimes = detect_market_regime(close)
    result["regime_trend"] = regimes["regime_trend"]
    result["regime_vol"] = regimes["regime_vol"]

    if with_garch:
        result["garch_vol"] = garch_volatility(close)

    return result
