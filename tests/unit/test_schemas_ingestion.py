"""Tests des schémas Pydantic d'ingestion."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.schemas.ingestion import DataSource, PriceData


@pytest.mark.unit
def test_price_data_valid() -> None:
    p = PriceData(
        ticker="SNTS",
        trade_date=date(2025, 1, 15),
        close_price=Decimal("12500"),
        volume=1000,
        source=DataSource.BRVM,
    )
    assert p.ticker == "SNTS"
    assert p.close_price == Decimal("12500")


@pytest.mark.unit
def test_price_data_ticker_uppercased() -> None:
    p = PriceData(
        ticker="snts",
        trade_date=date.today(),
        close_price=Decimal("100"),
        source=DataSource.BRVM,
    )
    assert p.ticker == "SNTS"


@pytest.mark.unit
def test_price_data_rejects_zero_close() -> None:
    with pytest.raises(ValidationError):
        PriceData(
            ticker="SNTS",
            trade_date=date.today(),
            close_price=Decimal("0"),
            source=DataSource.BRVM,
        )


@pytest.mark.unit
def test_price_data_rejects_negative_close() -> None:
    with pytest.raises(ValidationError):
        PriceData(
            ticker="SNTS",
            trade_date=date.today(),
            close_price=Decimal("-100"),
            source=DataSource.BRVM,
        )


@pytest.mark.unit
def test_price_data_rejects_high_below_close() -> None:
    """high < close doit lever — incohérence OHLC."""
    with pytest.raises(ValidationError):
        PriceData(
            ticker="SNTS",
            trade_date=date.today(),
            close_price=Decimal("12000"),
            high_price=Decimal("11000"),  # < close, incohérent
            source=DataSource.BRVM,
        )


@pytest.mark.unit
def test_price_data_rejects_low_above_close() -> None:
    with pytest.raises(ValidationError):
        PriceData(
            ticker="SNTS",
            trade_date=date.today(),
            close_price=Decimal("12000"),
            low_price=Decimal("13000"),
            source=DataSource.BRVM,
        )


@pytest.mark.unit
def test_price_data_rejects_future_date() -> None:
    with pytest.raises(ValidationError):
        PriceData(
            ticker="SNTS",
            trade_date=date.today() + timedelta(days=1),
            close_price=Decimal("12000"),
            source=DataSource.BRVM,
        )


@pytest.mark.unit
def test_price_data_rejects_negative_volume() -> None:
    with pytest.raises(ValidationError):
        PriceData(
            ticker="SNTS",
            trade_date=date.today(),
            close_price=Decimal("12000"),
            volume=-10,
            source=DataSource.BRVM,
        )
