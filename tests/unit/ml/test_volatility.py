"""Tests ATR et Bollinger Bands — exactitude + causalite."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.ml.features.volatility import (
    atr,
    bollinger_bands,
    compute_volatility_features,
    true_range,
)


@pytest.fixture
def ohlc_data() -> pd.DataFrame:
    """OHLC synthetique deterministe."""
    np.random.seed(42)
    n = 300
    close = 1000 * np.exp(np.cumsum(np.random.normal(0.001, 0.02, n)))
    # high/low autour du close
    high = close * (1 + np.abs(np.random.normal(0, 0.01, n)))
    low = close * (1 - np.abs(np.random.normal(0, 0.01, n)))
    return pd.DataFrame({"high": high, "low": low, "close": close})


# ============================================================================
# EXACTITUDE
# ============================================================================
@pytest.mark.unit
def test_true_range_basic() -> None:
    """TR = max(h-l, |h-pc|, |l-pc|)."""
    high = pd.Series([12.0, 13])
    low = pd.Series([10.0, 11])
    close = pd.Series([11.0, 12])
    tr = true_range(high, low, close)
    # t1 : h-l=2, |13-11|=2, |11-11|=0 -> max=2
    assert tr.iloc[1] == 2.0


@pytest.mark.unit
def test_atr_positive(ohlc_data: pd.DataFrame) -> None:
    """L'ATR est toujours positif."""
    result = atr(ohlc_data["high"], ohlc_data["low"], ohlc_data["close"], 14)
    assert (result.dropna() > 0).all()


@pytest.mark.unit
def test_bollinger_ordering(ohlc_data: pd.DataFrame) -> None:
    """Bande haute >= milieu >= bande basse, toujours."""
    bb = bollinger_bands(ohlc_data["close"], 20, 2.0)
    valid = bb.dropna()
    assert (valid["bb_upper"] >= valid["bb_middle"]).all()
    assert (valid["bb_middle"] >= valid["bb_lower"]).all()


@pytest.mark.unit
def test_bollinger_percent_b(ohlc_data: pd.DataFrame) -> None:
    """%B = 0.5 quand le prix = milieu (approx)."""
    bb = bollinger_bands(ohlc_data["close"], 20, 2.0)
    # Quand close == middle, percent_b doit etre ~0.5
    valid = bb.dropna()
    # On verifie juste que percent_b est calcule et fini
    assert valid["bb_percent_b"].notna().all()


# ============================================================================
# CAUSALITE (anti look-ahead)
# ============================================================================
@pytest.mark.unit
def test_no_lookahead_atr(ohlc_data: pd.DataFrame) -> None:
    full = atr(ohlc_data["high"], ohlc_data["low"], ohlc_data["close"], 14)
    cutoff = 200
    truncated = atr(
        ohlc_data["high"].iloc[: cutoff + 1],
        ohlc_data["low"].iloc[: cutoff + 1],
        ohlc_data["close"].iloc[: cutoff + 1],
        14,
    )
    assert full.iloc[cutoff] == pytest.approx(truncated.iloc[cutoff], rel=1e-9)


@pytest.mark.unit
def test_no_lookahead_bollinger(ohlc_data: pd.DataFrame) -> None:
    full = bollinger_bands(ohlc_data["close"], 20, 2.0)
    cutoff = 150
    truncated = bollinger_bands(ohlc_data["close"].iloc[: cutoff + 1], 20, 2.0)
    assert full["bb_upper"].iloc[cutoff] == pytest.approx(
        truncated["bb_upper"].iloc[cutoff], rel=1e-9
    )


@pytest.mark.unit
def test_no_lookahead_full_volatility(ohlc_data: pd.DataFrame) -> None:
    full = compute_volatility_features(ohlc_data)
    cutoff = 250
    truncated = compute_volatility_features(ohlc_data.iloc[: cutoff + 1])
    feature_cols = [c for c in full.columns if c not in ("high", "low", "close")]
    for col in feature_cols:
        fv = full[col].iloc[cutoff]
        tv = truncated[col].iloc[cutoff]
        if pd.isna(fv) and pd.isna(tv):
            continue
        assert fv == pytest.approx(tv, rel=1e-9), f"Look-ahead sur {col}"


# ============================================================================
# Integration
# ============================================================================
@pytest.mark.unit
def test_compute_volatility_adds_columns(ohlc_data: pd.DataFrame) -> None:
    result = compute_volatility_features(ohlc_data)
    expected = ["atr_14", "bb_middle", "bb_upper", "bb_lower", "bb_width", "bb_percent_b"]
    for col in expected:
        assert col in result.columns


@pytest.mark.unit
def test_compute_volatility_requires_highlow() -> None:
    df = pd.DataFrame({"close": [1.0, 2, 3]})
    with pytest.raises(ValueError, match="manquantes"):
        compute_volatility_features(df)
