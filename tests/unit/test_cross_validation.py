"""Tests du service de validation croisée des prix."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from app.schemas.ingestion import DataSource, PriceData
from app.services.cross_validation import cross_validate


def _price(ticker: str, close: str, source: DataSource = DataSource.BRVM) -> PriceData:
    return PriceData(
        ticker=ticker,
        trade_date=date.today(),
        close_price=Decimal(close),
        source=source,
    )


@pytest.mark.unit
def test_cross_validate_perfect_match() -> None:
    primary = [_price("SNTS", "12500"), _price("SGBC", "9800")]
    secondary = [
        _price("SNTS", "12500", DataSource.SIKA),
        _price("SGBC", "9800", DataSource.SIKA),
    ]
    report = cross_validate(primary, secondary)
    assert len(report.matched_tickers) == 2
    assert len(report.divergent_tickers) == 0
    assert not report.has_critical_divergence


@pytest.mark.unit
def test_cross_validate_detects_divergence() -> None:
    """Écart > 1% doit être flaggé."""
    primary = [_price("SNTS", "12500")]
    secondary = [_price("SNTS", "13000", DataSource.SIKA)]  # +4% diff
    report = cross_validate(primary, secondary)
    assert len(report.divergent_tickers) == 1
    assert report.divergent_tickers[0][0] == "SNTS"


@pytest.mark.unit
def test_cross_validate_within_tolerance() -> None:
    """Écart < 1% doit être considéré OK."""
    primary = [_price("SNTS", "12500")]
    secondary = [_price("SNTS", "12550", DataSource.SIKA)]  # +0.4% diff
    report = cross_validate(primary, secondary)
    assert len(report.matched_tickers) == 1
    assert len(report.divergent_tickers) == 0


@pytest.mark.unit
def test_cross_validate_finds_only_in_primary() -> None:
    primary = [_price("SNTS", "12500"), _price("SGBC", "9800")]
    secondary = [_price("SNTS", "12500", DataSource.SIKA)]
    report = cross_validate(primary, secondary)
    assert report.only_in_primary == ["SGBC"]
    assert report.only_in_secondary == []


@pytest.mark.unit
def test_cross_validate_critical_divergence_threshold() -> None:
    """Si > 10% des tickers divergent → critical."""
    # 11 tickers : 2 divergent (18%) → critical
    primary = [_price(f"TIC{i:02d}", "1000") for i in range(11)]
    secondary = [_price(f"TIC{i:02d}", "1000", DataSource.SIKA) for i in range(9)] + [
        _price("TIC09", "1500", DataSource.SIKA),  # +50%
        _price("TIC10", "1500", DataSource.SIKA),  # +50%
    ]
    report = cross_validate(primary, secondary)
    assert report.has_critical_divergence is True
