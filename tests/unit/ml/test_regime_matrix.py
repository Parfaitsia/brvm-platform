"""Tests regimes, GARCH, et matrice de features."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.ml.features.matrix import (
    FEATURE_VERSION,
    build_feature_matrix,
    compute_feature_hash,
)
from app.ml.features.regime import detect_market_regime


@pytest.fixture
def trending_up() -> pd.Series:
    """Serie clairement haussiere."""
    return pd.Series([1000 * (1.005 ** i) for i in range(120)], name="close")


@pytest.fixture
def trending_down() -> pd.Series:
    """Serie clairement baissiere."""
    return pd.Series([2000 * (0.995 ** i) for i in range(120)], name="close")


@pytest.fixture
def full_ohlcv() -> pd.DataFrame:
    np.random.seed(42)
    n = 250
    close = 1000 * np.exp(np.cumsum(np.random.normal(0.001, 0.02, n)))
    high = close * (1 + np.abs(np.random.normal(0, 0.01, n)))
    low = close * (1 - np.abs(np.random.normal(0, 0.01, n)))
    volume = np.random.randint(100, 10000, n)
    return pd.DataFrame({"close": close, "high": high, "low": low, "volume": volume})


# ============================================================================
# Regimes
# ============================================================================
@pytest.mark.unit
def test_regime_detects_bull(trending_up: pd.Series) -> None:
    regimes = detect_market_regime(trending_up)
    # En fin de serie haussiere, on doit etre en BULL
    last = regimes["regime_trend"].dropna().iloc[-1]
    assert last == "BULL"


@pytest.mark.unit
def test_regime_detects_bear(trending_down: pd.Series) -> None:
    regimes = detect_market_regime(trending_down)
    last = regimes["regime_trend"].dropna().iloc[-1]
    assert last == "BEAR"


@pytest.mark.unit
def test_regime_vol_classified(full_ohlcv: pd.DataFrame) -> None:
    regimes = detect_market_regime(full_ohlcv["close"])
    valid = regimes["regime_vol"].dropna()
    assert set(valid.unique()).issubset({"HIGH_VOL", "LOW_VOL"})


@pytest.mark.unit
def test_regime_no_lookahead(full_ohlcv: pd.DataFrame) -> None:
    full = detect_market_regime(full_ohlcv["close"])
    cutoff = 200
    truncated = detect_market_regime(full_ohlcv["close"].iloc[: cutoff + 1])
    assert full["regime_trend"].iloc[cutoff] == truncated["regime_trend"].iloc[cutoff]


# ============================================================================
# Matrice de features
# ============================================================================
@pytest.mark.unit
def test_build_matrix_full(full_ohlcv: pd.DataFrame) -> None:
    """Avec OHLCV complet, toutes les familles de features sont presentes."""
    result = build_feature_matrix(full_ohlcv, with_garch=False)
    # Technique
    assert "rsi_14" in result.columns
    assert "macd" in result.columns
    # Volatilite (high/low presents)
    assert "atr_14" in result.columns
    assert "bb_upper" in result.columns
    # Regimes
    assert "regime_trend" in result.columns


@pytest.mark.unit
def test_build_matrix_close_only() -> None:
    """Avec close seul, pas d'ATR/Bollinger mais le reste fonctionne."""
    df = pd.DataFrame({"close": [1000 + i for i in range(100)]})
    result = build_feature_matrix(df, with_garch=False)
    assert "rsi_14" in result.columns
    assert "atr_14" not in result.columns  # pas de high/low
    assert "regime_trend" in result.columns


@pytest.mark.unit
def test_build_matrix_requires_close() -> None:
    df = pd.DataFrame({"volume": [1, 2, 3]})
    with pytest.raises(ValueError, match="close"):
        build_feature_matrix(df, with_garch=False)


# ============================================================================
# Feature hash (reproductibilite)
# ============================================================================
@pytest.mark.unit
def test_feature_hash_deterministic(full_ohlcv: pd.DataFrame) -> None:
    """Le meme input produit le meme hash."""
    result = build_feature_matrix(full_ohlcv, with_garch=False)
    cols = ["rsi_14", "macd", "sma_20"]
    row = result.iloc[-1]
    h1 = compute_feature_hash(row, cols)
    h2 = compute_feature_hash(row, cols)
    assert h1 == h2
    assert len(h1) == 64  # SHA-256


@pytest.mark.unit
def test_feature_hash_changes_with_data(full_ohlcv: pd.DataFrame) -> None:
    """Des inputs differents produisent des hash differents."""
    result = build_feature_matrix(full_ohlcv, with_garch=False)
    cols = ["rsi_14", "macd", "sma_20"]
    h1 = compute_feature_hash(result.iloc[-1], cols)
    h2 = compute_feature_hash(result.iloc[-2], cols)
    assert h1 != h2
