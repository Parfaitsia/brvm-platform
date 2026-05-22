"""Tests des indicateurs techniques.

Deux objectifs :
1. EXACTITUDE : les calculs donnent les bonnes valeurs (vs valeurs de reference).
2. CAUSALITE : aucun indicateur ne regarde le futur (test anti look-ahead).
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.ml.features.technical import (
    compute_technical_features,
    ema,
    historical_volatility,
    macd,
    momentum,
    obv,
    roc,
    rsi,
    sma,
)


@pytest.fixture
def sample_close() -> pd.Series:
    """Serie de prix synthetique deterministe pour tests reproductibles."""
    np.random.seed(42)
    # Marche aleatoire avec tendance legere haussiere
    base = 1000
    returns = np.random.normal(0.001, 0.02, 300)
    prices = base * np.exp(np.cumsum(returns))
    return pd.Series(prices, name="close")


@pytest.fixture
def sample_volume() -> pd.Series:
    np.random.seed(7)
    return pd.Series(np.random.randint(100, 10000, 300), name="volume")


# ============================================================================
# Tests EXACTITUDE
# ============================================================================
@pytest.mark.unit
def test_sma_basic() -> None:
    """SMA(3) sur [1,2,3,4,5] -> [NaN, NaN, 2, 3, 4]."""
    s = pd.Series([1.0, 2, 3, 4, 5])
    result = sma(s, 3)
    assert pd.isna(result.iloc[0])
    assert pd.isna(result.iloc[1])
    assert result.iloc[2] == 2.0
    assert result.iloc[3] == 3.0
    assert result.iloc[4] == 4.0


@pytest.mark.unit
def test_rsi_bounds(sample_close: pd.Series) -> None:
    """Le RSI doit toujours etre dans [0, 100]."""
    result = rsi(sample_close, 14)
    valid = result.dropna()
    assert (valid >= 0).all()
    assert (valid <= 100).all()


@pytest.mark.unit
def test_rsi_all_gains_is_100() -> None:
    """Une serie strictement croissante -> RSI tend vers 100."""
    s = pd.Series([float(i) for i in range(1, 50)])
    result = rsi(s, 14)
    # Apres stabilisation, RSI doit etre tres proche de 100
    assert result.dropna().iloc[-1] > 99


@pytest.mark.unit
def test_momentum_basic() -> None:
    """Momentum(2) sur [10,11,12,13] -> derniere valeur = 13/11."""
    s = pd.Series([10.0, 11, 12, 13])
    result = momentum(s, 2)
    assert result.iloc[3] == pytest.approx(13 / 11)


@pytest.mark.unit
def test_roc_basic() -> None:
    """ROC(1) sur [100, 110] -> 10%."""
    s = pd.Series([100.0, 110])
    result = roc(s, 1)
    assert result.iloc[1] == pytest.approx(10.0)


@pytest.mark.unit
def test_obv_direction() -> None:
    """OBV : hausse ajoute le volume, baisse le soustrait."""
    close = pd.Series([10.0, 11, 10, 12])  # +, -, +
    volume = pd.Series([100.0, 200, 150, 300])
    result = obv(close, volume)
    # t0: 0 (diff NaN -> 0)
    # t1: +200 (hausse) -> 200
    # t2: -150 (baisse) -> 50
    # t3: +300 (hausse) -> 350
    assert result.iloc[1] == 200
    assert result.iloc[2] == 50
    assert result.iloc[3] == 350


@pytest.mark.unit
def test_macd_columns(sample_close: pd.Series) -> None:
    """MACD retourne bien 3 colonnes."""
    result = macd(sample_close)
    assert list(result.columns) == ["macd", "macd_signal", "macd_hist"]
    # histogramme = macd - signal
    valid = result.dropna()
    np.testing.assert_allclose(
        valid["macd_hist"], valid["macd"] - valid["macd_signal"], rtol=1e-9
    )


@pytest.mark.unit
def test_volatility_positive(sample_close: pd.Series) -> None:
    """La volatilite est toujours positive."""
    result = historical_volatility(sample_close, 20)
    assert (result.dropna() >= 0).all()


# ============================================================================
# Tests CAUSALITE (anti look-ahead) — LE PLUS IMPORTANT
# ============================================================================
@pytest.mark.unit
def test_no_lookahead_rsi(sample_close: pd.Series) -> None:
    """Le RSI au jour t ne doit PAS changer si on ajoute des donnees apres t.

    Principe du test :
    - On calcule le RSI sur toute la serie.
    - On calcule le RSI sur la serie tronquee a t.
    - La valeur a t doit etre IDENTIQUE dans les deux cas.
    Si elle differe, c'est qu'il y a fuite du futur.
    """
    full = rsi(sample_close, 14)
    cutoff = 200
    truncated = rsi(sample_close.iloc[: cutoff + 1], 14)
    # La valeur au point cutoff doit etre identique
    assert full.iloc[cutoff] == pytest.approx(truncated.iloc[cutoff], rel=1e-9)


@pytest.mark.unit
def test_no_lookahead_sma(sample_close: pd.Series) -> None:
    full = sma(sample_close, 20)
    cutoff = 150
    truncated = sma(sample_close.iloc[: cutoff + 1], 20)
    assert full.iloc[cutoff] == pytest.approx(truncated.iloc[cutoff], rel=1e-9)


@pytest.mark.unit
def test_no_lookahead_macd(sample_close: pd.Series) -> None:
    full = macd(sample_close)
    cutoff = 200
    truncated = macd(sample_close.iloc[: cutoff + 1])
    assert full["macd"].iloc[cutoff] == pytest.approx(
        truncated["macd"].iloc[cutoff], rel=1e-9
    )


@pytest.mark.unit
def test_no_lookahead_full_pipeline(
    sample_close: pd.Series, sample_volume: pd.Series
) -> None:
    """Test global : tout le pipeline de features est causal."""
    df = pd.DataFrame({"close": sample_close, "volume": sample_volume})

    full = compute_technical_features(df)
    cutoff = 250
    truncated = compute_technical_features(df.iloc[: cutoff + 1])

    # Pour chaque feature, la valeur a cutoff doit etre identique
    feature_cols = [c for c in full.columns if c not in ("close", "volume")]
    for col in feature_cols:
        full_val = full[col].iloc[cutoff]
        trunc_val = truncated[col].iloc[cutoff]
        if pd.isna(full_val) and pd.isna(trunc_val):
            continue
        assert full_val == pytest.approx(trunc_val, rel=1e-9), (
            f"LOOK-AHEAD detecte sur '{col}': "
            f"full={full_val} vs truncated={trunc_val}"
        )


# ============================================================================
# Test integration pipeline complet
# ============================================================================
@pytest.mark.unit
def test_compute_features_adds_columns(
    sample_close: pd.Series, sample_volume: pd.Series
) -> None:
    df = pd.DataFrame({"close": sample_close, "volume": sample_volume})
    result = compute_technical_features(df)

    expected = [
        "rsi_14", "macd", "macd_signal", "macd_hist",
        "sma_20", "sma_50", "sma_200", "ema_20",
        "price_to_sma20", "price_to_sma50",
        "momentum_20", "roc_20", "log_return", "hist_vol_20", "obv",
    ]
    for col in expected:
        assert col in result.columns, f"Colonne manquante : {col}"


@pytest.mark.unit
def test_compute_features_requires_close() -> None:
    df = pd.DataFrame({"volume": [1, 2, 3]})
    with pytest.raises(ValueError, match="close"):
        compute_technical_features(df)
